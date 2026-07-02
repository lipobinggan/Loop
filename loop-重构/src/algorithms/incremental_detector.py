"""增量式电容拐点检测。

算法输入不是完整 EIS 谱，而是每次 GEIS 扫频中某个特征频率附近的电容点。
随着充电/放电进行，这些点组成一条 “TimeInStep_s - Capacitance_F” 曲线。

检测流程：
1. 学习期：积累到 max_time_threshold，期间不触发停止。
2. 动态阈值：如果 time_threshold=None，就用二段拟合自动寻找稳定/近线性段开始时间。
3. 统计边界：在 [time_threshold, max_time_threshold] 内计算一阶导数上界。
4. 判断期：后续导数连续超过边界 min_seq_len 次，则认为出现拐点。
"""

import base64
import concurrent.futures
import logging
import os
import re
import tempfile
from collections import deque
from typing import List, Optional

import numpy as np

try:
    import matplotlib.pyplot as plt
except ImportError:
    plt = None

try:
    import requests
except ImportError:
    requests = None


LLM_TIMEOUT = 60
DEFAULT_DYNAMIC_TIME_THRESHOLD = 200.0
# 默认 key 来自旧版 GUI 脚本；生产部署时仍建议用环境变量覆盖，避免多人协作时频繁改代码。
DEFAULT_GEMINI_API_KEY = "sk-gZ8NVw28b0FIJ6MrwPOonOXIrUFOcj6MvyDwmnv4FgRXBpal"

def _get_boxplot_upper(arr: np.ndarray, factor: float = 1.5) -> float:
    """用箱线图上界作为异常导数阈值。"""
    q1, q3 = np.percentile(arr, [25, 75])
    return q3 + factor * (q3 - q1)


def _smooth_cs(values: np.ndarray, window_size: int) -> np.ndarray:
    """简单滑动平均，用于降低动态阈值拟合时的局部噪声影响。"""
    if window_size <= 1 or len(values) < window_size:
        return values.copy()
    return np.convolve(values, np.ones(window_size) / window_size, mode="same")


def _generate_llm_input_image(
    times: np.ndarray,
    capacitances: np.ndarray,
    cycle_num: Optional[int],
    max_time: float,
    save_path: str,
) -> None:
    """把当前学习期曲线保存成图片，供视觉 LLM 判断近线性段起点。"""
    if plt is None:
        raise RuntimeError("matplotlib is required for LLM fallback image generation.")

    plt.figure(figsize=(8, 6))
    plt.plot(times, capacitances, color="blue", linewidth=2, label="Capacitance")
    title_cycle = f"Cycle {cycle_num}" if cycle_num is not None else "Current Cycle"
    plt.title(f"{title_cycle} - Capacitance vs Time (0-{max_time:g}s)", fontsize=14)
    plt.xlabel("Time (s)", fontsize=12)
    plt.ylabel("Capacitance (F)", fontsize=12)
    plt.grid(True, linestyle="--", alpha=0.7)
    plt.legend(loc="lower right")
    plt.tight_layout()
    plt.savefig(save_path, dpi=150)
    plt.close()


def _call_vision_api(image_path: str, prompt: str) -> str:
    """调用视觉模型接口。

    环境变量优先级：
    - GEMINI_API_KEY / ZETATECHS_API_KEY：API key。
    - GEMINI_VISION_MODEL：模型名。
    - GEMINI_API_BASE：接口 base URL。
    """
    if requests is None:
        raise RuntimeError("requests is required for LLM fallback.")

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("ZETATECHS_API_KEY") or DEFAULT_GEMINI_API_KEY
    if not api_key:
        raise RuntimeError("Set GEMINI_API_KEY or ZETATECHS_API_KEY to enable LLM fallback.")

    with open(image_path, "rb") as image_file:
        base64_image = base64.b64encode(image_file.read()).decode("utf-8")

    model = os.getenv("GEMINI_VISION_MODEL", "gemini-3.1-pro-preview")
    base_url = os.getenv("GEMINI_API_BASE", "https://api.zetatechs.com/v1beta")
    url = f"{base_url}/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/png", "data": base64_image}},
                ]
            }
        ],
        "generationConfig": {"temperature": 0.1},
    }

    response = requests.post(
        url,
        headers={"Content-Type": "application/json"},
        json=payload,
        timeout=LLM_TIMEOUT - 5,
    )
    response.raise_for_status()
    data = response.json()

    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ValueError("Unexpected vision API response format.") from exc


def _llm_baseline_solution(image_path: str) -> float:
    """让视觉 LLM 给出近线性末端区域的开始时间。"""
    prompt = (
        "Check whether the curve develops a nearly straight-line region toward the end. "
        "Identify the time at which the end segment begins to appear approximately linear. "
        "Ignore small local fluctuations, noise, or minor dips near the end, and base the "
        "judgment on the overall end-trend rather than subtle local changes. "
        "Return a single estimated start time for the near-linear region. ONLY return a number."
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_call_vision_api, image_path, prompt)
        try:
            llm_response_text = future.result(timeout=LLM_TIMEOUT)
            logging.info("LLM raw response for dynamic time threshold: %r", llm_response_text.strip())

            match = re.search(r"\d+\.?\d*", llm_response_text)
            if match:
                result_time = float(match.group())
                logging.info("LLM parsed dynamic time threshold: %.2fs", result_time)
                return result_time

            logging.warning(
                "Could not parse a numeric dynamic time threshold from LLM response; using %.1fs.",
                DEFAULT_DYNAMIC_TIME_THRESHOLD,
            )
            return DEFAULT_DYNAMIC_TIME_THRESHOLD
        except concurrent.futures.TimeoutError:
            logging.warning(
                "LLM request timed out after %ss; using %.1fs.",
                LLM_TIMEOUT,
                DEFAULT_DYNAMIC_TIME_THRESHOLD,
            )
            return DEFAULT_DYNAMIC_TIME_THRESHOLD
        except Exception as exc:
            logging.error(
                "LLM dynamic time threshold fallback failed: %s; using %.1fs.",
                exc,
                DEFAULT_DYNAMIC_TIME_THRESHOLD,
            )
            return DEFAULT_DYNAMIC_TIME_THRESHOLD


def calculate_dynamic_time_threshold(
    times: np.ndarray,
    capacitances: np.ndarray,
    cycle_num: Optional[int],
    max_time: float,
    smoothing_window_size: int = 5,
    min_r2_for_fit: float = 0.97,
    use_llm_fallback: bool = True,
) -> float:
    """
    使用“前段二次曲线 + 后段直线”的二段拟合计算 time_threshold。

    best_bp 是最佳分割点：分割点之前用二次多项式描述非线性变化，
    分割点之后用直线描述趋于线性的末端区域。若整体 R2 不够高，
    说明自动拟合不可信，则调用视觉 LLM；LLM 也失败时返回默认值。
    """
    x = np.asarray(times, dtype=float)
    y = _smooth_cs(np.asarray(capacitances, dtype=float), smoothing_window_size)

    finite_mask = np.isfinite(x) & np.isfinite(y)
    x = x[finite_mask]
    y = y[finite_mask]

    order = np.argsort(x)
    x = x[order]
    y = y[order]

    def trigger_llm() -> float:
        """统一处理 LLM 图片生成、请求和临时文件清理。"""
        if not use_llm_fallback:
            return DEFAULT_DYNAMIC_TIME_THRESHOLD

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            image_path = tmp.name
        try:
            _generate_llm_input_image(x, y, cycle_num, max_time, image_path)
            return _llm_baseline_solution(image_path)
        finally:
            if os.path.exists(image_path):
                os.remove(image_path)

    if len(x) < 10:
        logging.warning("Not enough points for dynamic time threshold fit; using fallback.")
        return trigger_llm()

    best_sse = float("inf")
    best_bp = -1

    sst = np.sum((y - np.mean(y)) ** 2)
    if sst == 0:
        logging.warning("Capacitance series has no variance; using dynamic threshold fallback.")
        return trigger_llm()

    for bp in range(5, len(x) - 5):
        # 两端各保留至少 5 个点，避免拟合段太短导致阈值不稳定。
        x1, y1 = x[:bp], y[:bp]
        x2, y2 = x[bp:], y[bp:]

        try:
            coeff1 = np.polyfit(x1, y1, 2)
            coeff2 = np.polyfit(x2, y2, 1)
        except (np.linalg.LinAlgError, ValueError):
            continue

        pred1 = np.polyval(coeff1, x1)
        pred2 = np.polyval(coeff2, x2)
        sse = np.sum((y1 - pred1) ** 2) + np.sum((y2 - pred2) ** 2)

        if sse < best_sse:
            best_sse = sse
            best_bp = bp

    r2 = 1 - (best_sse / sst)
    if r2 < min_r2_for_fit or best_bp == -1:
        logging.warning("Dynamic fit R2 %.4f below %.2f; falling back to LLM/default.", r2, min_r2_for_fit)
        return trigger_llm()

    dynamic_time = float(x[best_bp])
    logging.info("Dynamic time_threshold calculated: %.2fs (R2=%.4f)", dynamic_time, r2)
    return dynamic_time

class IncrementalElbowDetector:
    """
    增量式有状态拐点检测器。

    一个 detector 对象可以被复用，但每次新的充电/放电 step 开始时必须 reset。
    run_geis_scan 已经会自动调用 reset_for_new_cycle；示例脚本也为每个 step 创建新对象。
    """
    def __init__(
        self,
        time_threshold: Optional[float] = None,
        max_time_threshold: float = 500.0,
        diff_n: int = 5,
        average_window_size: int = 1,
        min_seq_len: int = 5,
        dynamic_smoothing_window_size: int = 5,
        dynamic_min_r2: float = 0.97,
        use_llm_fallback: bool = True,
    ) -> None:
        
        self.time_threshold = time_threshold
        self.max_time_threshold = max_time_threshold
        self.diff_n = diff_n
        self.average_window_size = average_window_size
        self.min_seq_len = min_seq_len
        self.dynamic_smoothing_window_size = dynamic_smoothing_window_size
        self.dynamic_min_r2 = dynamic_min_r2
        self.use_llm_fallback = use_llm_fallback

        self.buffer_size = self.average_window_size + self.diff_n
        self.initial_time_threshold = time_threshold
        self.reset_for_new_cycle()

        logging.info("IncrementalElbowDetector v2.3 (dynamic threshold + LLM fallback) initialized.")

    def reset_for_new_cycle(self) -> None:
        """
        清空上一轮充放电的历史状态。

        如果初始化时 time_threshold=None，这里会把 time_threshold 恢复为 None，
        确保每个充电/放电循环都会重新动态计算阈值。
        """
        self.time_threshold = self.initial_time_threshold
        self.times = deque(maxlen=self.buffer_size)
        self.cs_raw = deque(maxlen=self.buffer_size)
        self.cs_smooth = deque(maxlen=self.buffer_size)
        
        self.historical_times: List[float] = []
        self.historical_cs_raw: List[float] = []
        self.historical_deriv1: List[float] = []

        self.trigger_threshold: float = np.inf
        self.bounds_finalized: bool = False
        self.exceedance_run: int = 0
        self.triggered: bool = False

    def _calculate_slope(self, x_deque: deque, y_deque: deque) -> float:
        """在最近 diff_n 个点上做一次线性拟合，返回电容随时间变化的一阶斜率。"""
        if len(x_deque) < self.diff_n:
            return np.nan
        
        x_win = np.array(list(x_deque)[-self.diff_n:])
        y_win = np.array(list(y_deque)[-self.diff_n:])
        
        try:
            return np.polyfit(x_win, y_win, 1)[0]
        except (np.linalg.LinAlgError, ValueError):
            return np.nan

    def add_point(self, t: float, cs: float, cycle_num: Optional[int] = None) -> bool:
        """
        输入一个新的特征频率电容点。

        返回 True 表示已经触发拐点，协议层应停止当前通道。
        """
        if self.triggered:
            return True

        self.times.append(t)
        self.cs_raw.append(cs)
        self.historical_times.append(t)
        self.historical_cs_raw.append(cs)

        if len(self.cs_raw) < self.average_window_size:
            smoothed_val = np.mean(list(self.cs_raw))
        else:
            window = list(self.cs_raw)[-self.average_window_size:]
            smoothed_val = np.mean(window)
        self.cs_smooth.append(smoothed_val)

        slope1 = self._calculate_slope(self.times, self.cs_smooth)
        self.historical_deriv1.append(slope1)

        # --- 严格区分学习期和判断期 ---

        # 1. 学习期与边界固化。
        if not self.bounds_finalized:
            # 时间超过 max_time_threshold 时，才计算动态 time_threshold 和统计阈值。
            if t > self.max_time_threshold:
                if self.time_threshold is None:
                    self.time_threshold = calculate_dynamic_time_threshold(
                        np.array(self.historical_times),
                        np.array(self.historical_cs_raw),
                        cycle_num=cycle_num,
                        max_time=self.max_time_threshold,
                        smoothing_window_size=self.dynamic_smoothing_window_size,
                        min_r2_for_fit=self.dynamic_min_r2,
                        use_llm_fallback=self.use_llm_fallback,
                    )
                self.update_bounds()
                logging.info(f"Statistical bounds finalized at t={t:.2f}s. Threshold: {self.trigger_threshold:.2e}")
                self.bounds_finalized = True
            # 学习期不做触发判断，避免早期噪声导致误停。
            return False

        # 2. 判断期：只有边界固化后才检查连续超阈值。
        latest_deriv = self.historical_deriv1[-1]
        if not np.isnan(latest_deriv) and latest_deriv > self.trigger_threshold:
            self.exceedance_run += 1
        else:
            self.exceedance_run = 0
            
        if self.exceedance_run >= self.min_seq_len:
            logging.warning(f"IncrementalElbowDetector TRIGGERED at t={t:.2f}s after a run of {self.exceedance_run} points.")
            self.triggered = True
            return True
            
        return False

    def update_bounds(self) -> None:
        """
        根据学习窗口内的一阶导数分布计算触发阈值。

        只使用 [time_threshold, max_time_threshold] 之间的数据，
        因为这段被认为是相对稳定或近线性的基线区域。
        """
        if len(self.historical_times) < self.diff_n * 2:
            return
        if self.time_threshold is None:
            logging.warning("Cannot update bounds before time_threshold has been set.")
            return

        times_arr = np.array(self.historical_times)
        derivs_arr = np.array(self.historical_deriv1)

        box_mask = (times_arr >= self.time_threshold) & (times_arr <= self.max_time_threshold)
        valid_derivs = derivs_arr[box_mask]
        valid_derivs = valid_derivs[~np.isnan(valid_derivs)]
        
        if len(valid_derivs) > self.diff_n:
            self.trigger_threshold = _get_boxplot_upper(valid_derivs)
