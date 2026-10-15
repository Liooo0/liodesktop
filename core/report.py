"""核验报告结构化与导出(纯函数, 便于单测)

把 LLM 的自由文本输出收敛成甲方要看的「权威质询报告」结构:
    结论评级 Badge → 核心事实清单 → 证据链溯源 → 质询建议 → 一键导出

设计要点: 全部是纯函数, 不依赖网络与 LLM, 解析失败也绝不抛异常 ——
现场演示时哪怕模型返回一坨乱码, 界面也必须有一份能看的报告。
"""
import json
import re

# 四档结论评级(与 UI 徽章一一对应)
RATINGS = {
    "confirmed": {
        "level": "confirmed", "label": "官方证实", "icon": "✅",
        "badge": "✅ 官方证实", "confidence": 92,
        "summary": "证据链完整, 官方仓库/模型卡可直接对应, 消息可信。",
    },
    "partial": {
        "level": "partial", "label": "部分存疑", "icon": "⚠️",
        "badge": "⚠️ 部分存疑", "confidence": 62,
        "summary": "核心事实成立, 但夸张表述或细节数据无法完全印证。",
    },
    "rumor": {
        "level": "rumor", "label": "纯属谣言", "icon": "❌",
        "badge": "❌ 纯属谣言", "confidence": 88,
        "summary": "证据与说法直接冲突, 官方渠道查无此物。",
    },
    "insufficient": {
        "level": "insufficient", "label": "证据不足", "icon": "🔍",
        "badge": "🔍 证据不足", "confidence": 30,
        "summary": "公开渠道未检索到可交叉验证的一手证据, 建议观望。",
    },
}
DEFAULT_LEVEL = "insufficient"

# 关键词 → 评级(LLM 没按 JSON 输出时的兜底)
_KEYWORD_MAP = [
    ("confirmed", ("官方证实", "完全属实", "属实", "已被证实", "确认发布", "confirmed", "true")),
    ("rumor", ("纯属谣言", "不实", "谣言", "假消息", "伪造", "rumor", "false")),
    ("partial", ("部分属实", "部分存疑", "部分真实", "夸大", "存疑", "partial")),
    ("insufficient", ("证据不足", "无法确认", "无法判断", "缺乏证据", "insufficient", "unknown")),
]
_LEVELS = tuple(RATINGS.keys())


def normalize_rating(value):
    """把任意输入(中文标签/英文 level/置信度)收敛成标准评级 dict。"""
    if isinstance(value, dict):
        level = str(value.get("level") or value.get("verdict") or "").strip().lower()
        if level in RATINGS:
            out = dict(RATINGS[level])
            conf = value.get("confidence")
            if isinstance(conf, (int, float)) and 0 <= conf <= 100:
                out["confidence"] = int(conf)
            return out
        value = value.get("label") or value.get("summary") or ""
    text = str(value or "").strip().lower()
    if text in RATINGS:
        return dict(RATINGS[text])
    for level, words in _KEYWORD_MAP:
        if any(w.lower() in text for w in words):
            return dict(RATINGS[level])
    return dict(RATINGS[DEFAULT_LEVEL])


def _strip_fence(text):
    """剥掉 ```json ... ``` 围栏。"""
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text or "")
    return m.group(1).strip() if m else (text or "").strip()


def _extract_json(text):
    """尽力从文本里抠出一个 JSON 对象; 失败返回 None。"""
    if not text:
        return None
    body = _strip_fence(text)
    for candidate in (body, text):
        start, end = candidate.find("{"), candidate.rfind("}")
        if start == -1 or end <= start:
            continue
        try:
            obj = json.loads(candidate[start:end + 1])
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _as_list(value, limit=6):
    """把任意输入整理成干净字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        parts = [p.strip(" -•*\t") for p in value.splitlines()]
    elif isinstance(value, (list, tuple)):
        parts = [str(v).strip() for v in value]
    else:
        parts = [str(value).strip()]
    return [p for p in parts if p][:limit]


def parse_verdict(raw, fallback_text=""):
    """把 LLM 原始输出解析成结构化报告字段。

    永远返回可用结构 —— 解析失败时降级为「证据不足」+ 原始文本正文。
    """
    obj = _extract_json(raw)
    body = (raw or "").strip()

    if obj:
        rating = normalize_rating({**obj, "level": obj.get("verdict") or obj.get("level") or obj.get("rating")})
        key_points = _as_list(obj.get("key_points") or obj.get("facts") or obj.get("核心事实"))
        angles = _as_list(obj.get("inquiry_angles") or obj.get("angles") or obj.get("质询建议"))
        report = str(obj.get("report") or obj.get("summary") or "").strip()
        headline = str(obj.get("headline") or obj.get("one_liner") or "").strip()
        if not report:
            report = body if not key_points else "\n".join(f"- {p}" for p in key_points)
    else:
        rating = normalize_rating(body)
        key_points, angles, headline = [], [], ""
        report = body or fallback_text

    if not key_points:
        key_points = _bullets_from_markdown(report)[:5] or ([fallback_text] if fallback_text else [])
    if not headline:
        headline = rating["summary"]

    return {
        "rating": rating,
        "key_points": key_points,
        "inquiry_angles": angles or _default_angles(rating),
        "report": report,
        "headline": headline,
    }


def _bullets_from_markdown(text, limit=6):
    """从 Markdown 正文里抽列表项当作核心事实(解析失败的降级路径)。"""
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if re.match(r"^([-*•]|\d+[.、)])\s+", s):
            item = re.sub(r"^([-*•]|\d+[.、)])\s+", "", s).strip()
            item = re.sub(r"\*\*(.+?)\*\*", r"\1", item)
            if item:
                out.append(item)
        if len(out) >= limit:
            break
    return out


def _default_angles(rating):
    """LLM 没给质询建议时的兜底(按评级给差异化追问方向)。"""
    level = rating.get("level")
    if level == "confirmed":
        return ["官方模型卡的实际评测数据是否与传闻一致?",
                "许可协议是否允许商用, 有无附加条款?",
                "同规模竞品的公开跑分对比如何?"]
    if level == "rumor":
        return ["消息最初来源是谁? 是否存在断章取义的截图?",
                "官方渠道是否已发布辟谣或澄清声明?",
                "传播链条中是否混入了旧版本/同名项目的信息?"]
    if level == "partial":
        return ["传闻中哪些数字有官方来源, 哪些是二手转述?",
                "「媲美旗舰」这类表述的评测基准是什么?",
                "硬件门槛(显存/量化)是否有实测复现?"]
    return ["官方发布渠道(HF 模型卡 / GitHub Release)是否已更新?",
            "是否有第三方独立复现或权威媒体跟进报道?",
            "建议等待多少小时再回看该消息?"]


def to_markdown(result):
    """核验结果 → 可粘贴到周报/IM 的 Markdown 报告。"""
    result = result or {}
    rating = normalize_rating(result.get("rating"))
    raw_models = result.get("models") or []
    models = [str(m.get("name") if isinstance(m, dict) else m) for m in raw_models if m]
    lines = [
        "# LioDesktop 情报核验报告",
        "",
        f"**核验对象**: {result.get('text') or '(未记录)'}",
        f"**结论评级**: {rating['badge']}  ·  置信度 {rating['confidence']}%",
        f"**识别模型**: {' / '.join(models) if models else '未识别到已知模型名'}",
        "",
        "## 核心事实",
    ]
    points = _as_list(result.get("key_points")) or ["(无)"]
    lines += [f"- {p}" for p in points]
    lines += ["", "## 证据链溯源"]
    sources = result.get("sources") or []
    if sources:
        for s in sources:
            lines.append(f"- [{s.get('label', '来源')}]({s.get('url', '')}) — {s.get('detail', '')}")
    else:
        lines += [f"- {e}" for e in (result.get("evidence") or ["(无)"])]
    lines += ["", "## 质询建议"]
    lines += [f"- {a}" for a in (_as_list(result.get("inquiry_angles")) or ["(无)"])]
    lines += ["", "## 详细分析", "", result.get("report") or "(无)", "",
              "---", "_本报告由 LioDesktop 模型情报核验台生成, 证据来自 HuggingFace / GitHub 公开数据。_"]
    return "\n".join(lines)


def to_broadcast(result, seconds=50):
    """核验结果 → 50 秒口播/汇报快讯稿。"""
    result = result or {}
    rating = normalize_rating(result.get("rating"))
    raw_models = result.get("models") or []
    models = [str(m.get("name") if isinstance(m, dict) else m) for m in raw_models if m]
    points = _as_list(result.get("key_points"), limit=3)
    lead = f"{rating['icon']}【情报速递】{rating['label']}"
    body = [
        lead,
        "",
        f"今天我们核验了一条关于 {('、'.join(models) if models else 'AI 新模型')} 的传闻。",
        f"结论:{rating['badge']}, 置信度 {rating['confidence']}%。{result.get('headline') or rating['summary']}",
    ]
    if points:
        body.append("关键数据:")
        body += [f"  {i + 1}. {p}" for i, p in enumerate(points)]
    angles = _as_list(result.get("inquiry_angles"), limit=2)
    if angles:
        body.append("我们接下来会重点追问:" + "、".join(angles[:2]) + "。")
    body += ["", f"(以上核验约 {seconds} 秒可播完, 证据均来自公开渠道, 数据不出本地。)"]
    return "\n".join(body)
