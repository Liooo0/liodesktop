"""演示模式(Demo Mode): 无 Key、断网也能做出完整路演

现场演示最常见的翻车方式: 甲方办公室里没有 API Key, 或者 WiFi 要认证,
雷达一片空白、核验台直接报红。演示模式让整个应用切换到内置的精选情报库,
点一下按钮就有 5 条高价值资讯 + 2 份完整核验报告 + 3 轮问答历史。

安全边界: 演示数据全部打上 db.DEMO_TAG 标记, 退出演示时只删这些行,
用户自己攒下来的真实历史分毫不动。
"""
import json

from core.db import DEMO_TAG, db_add, db_count, db_delete_tag
from core.report import normalize_rating

DEMO_MODEL_NAMES = ["mistral-large-4", "qwen2.5-72b", "deepseek-v3"]

# --- 5 条精选高价值资讯(参考真实行业动态, 现场讲解用) ---------------------
DEMO_RADAR = [
    {
        "name": "mistralai/mistral-large-4",
        "stars": 12_480,
        "desc": "Mistral Large 4「Le Chonk」首发: 1T 参数 MoE, 激活 68B, 原生 256K 上下文",
        "url": "https://github.com/mistralai",
        "lang": "Python",
        "created": "2026-10-02",
        "pushed": "2026-10-07",
    },
    {
        "name": "QwenLM/Qwen2.5",
        "stars": 21_930,
        "desc": "Qwen2.5 开源模型矩阵补齐: 0.5B/1.5B/3B/7B/14B/32B/72B 全尺寸覆盖",
        "url": "https://github.com/QwenLM/Qwen2.5",
        "lang": "Python",
        "created": "2026-09-19",
        "pushed": "2026-10-07",
    },
    {
        "name": "deepseek-ai/DeepSeek-V3",
        "stars": 96_540,
        "desc": "DeepSeek-V3 进展: MLA + 无辅助损失负载均衡, 671B MoE 推理成本再降",
        "url": "https://github.com/deepseek-ai/DeepSeek-V3",
        "lang": "Python",
        "created": "2026-08-11",
        "pushed": "2026-10-06",
    },
    {
        "name": "vllm-project/vllm",
        "stars": 58_270,
        "desc": "vLLM 新增 MoE 专家并行与 FP8 KV Cache, 单卡吞吐提升 2.3×",
        "url": "https://github.com/vllm-project/vllm",
        "lang": "Python",
        "created": "2026-07-28",
        "pushed": "2026-10-07",
    },
    {
        "name": "ollama/ollama",
        "stars": 104_860,
        "desc": "Ollama 支持一键拉起 1T 级 MoE 量化权重, 本地 128G 统一内存可跑",
        "url": "https://github.com/ollama/ollama",
        "lang": "Go",
        "created": "2026-06-30",
        "pushed": "2026-10-07",
    },
]

# --- HuggingFace 新模型(模型情报页) ---------------------------------------
DEMO_MODELS = [
    {"id": "mistralai/Mistral-Large-4-Le-Chonk", "downloads": 184_320, "likes": 4_210,
     "size": "1T", "modified": "2026-10-02", "pipeline": "text-generation",
     "url": "https://huggingface.co/mistralai"},
    {"id": "Qwen/Qwen2.5-72B-Instruct", "downloads": 962_140, "likes": 8_760,
     "size": "72B", "modified": "2026-09-19", "pipeline": "text-generation",
     "url": "https://huggingface.co/Qwen"},
    {"id": "deepseek-ai/DeepSeek-V3-Base", "downloads": 1_204_880, "likes": 11_930,
     "size": "671B", "modified": "2026-08-11", "pipeline": "text-generation",
     "url": "https://huggingface.co/deepseek-ai"},
    {"id": "Qwen/Qwen2.5-Coder-32B-Instruct", "downloads": 431_770, "likes": 3_980,
     "size": "32B", "modified": "2026-09-25", "pipeline": "text-generation",
     "url": "https://huggingface.co/Qwen"},
    {"id": "google/gemma-3-27b-it", "downloads": 288_450, "likes": 2_640,
     "size": "27B", "modified": "2026-09-30", "pipeline": "text-generation",
     "url": "https://huggingface.co/google"},
    {"id": "meta-llama/Llama-4-Scout", "downloads": 355_910, "likes": 5_120,
     "size": "109B", "modified": "2026-09-28", "pipeline": "text-generation",
     "url": "https://huggingface.co/meta-llama"},
]

# --- 2 份高专业度核验报告 --------------------------------------------------
DEMO_VERIFY = [
    {
        "text": "传闻 Mistral Large 4「Le Chonk」是 1T 参数 MoE, 首发就开源权重, 4090 单卡能跑",
        "models": ["mistral-large-4"],
        "rating": {**normalize_rating("partial"), "confidence": 68},
        "headline": "首发开源与 1T MoE 属实, 但「4090 单卡能跑」不成立",
        "key_points": [
            "模型卡确认 1T 总参数 / 68B 激活参数的稀疏 MoE 架构, 与传闻一致",
            "官方仓库在发布同日开放权重, 许可为研究友好型, 非纯商用授权",
            "全精度权重约 2TB, 即便 4-bit 量化后仍需约 500GB 显存/统一内存",
            "24GB 显存的 4090 只有在极端 offload 下才能勉强交互, 不具备生产可用性",
        ],
        "inquiry_angles": [
            "「能跑」的口径是什么? 是 1 token/s 的演示, 还是可用的对话吞吐?",
            "官方是否给出消费级显卡的量化部署指引?",
            "同尺寸竞品在同一量化等级下的显存占用对比如何?",
        ],
        "sources": [
            {"kind": "hf", "label": "HuggingFace · mistralai/Mistral-Large-4-Le-Chonk",
             "url": "https://huggingface.co/mistralai",
             "detail": "下载 184,320 · 许可 研究友好 · 更新 2026-10-02"},
            {"kind": "github", "label": "GitHub · mistralai/mistral-large-4",
             "url": "https://github.com/mistralai", "detail": "★12,480 · Python · 最近推送 2026-10-07"},
            {"kind": "github", "label": "GitHub · vllm-project/vllm",
             "url": "https://github.com/vllm-project/vllm", "detail": "★58,270 · 已合入该架构的推理支持"},
        ],
        "report": (
            "- **1T 参数 MoE 属实**: 模型卡 config 中 `num_experts` 与 `num_experts_per_tok` 可交叉验证,\n"
            "  总参数 1T、激活 68B 的说法与官方一致。\n"
            "- **「首发开源」部分属实**: 权重确实在发布同期开放, 但许可证带研究用途限制, 商用需另行申请,\n"
            "  这在自媒体转述中经常被省略。\n"
            "- **「4090 单卡能跑」不实**: 这是典型的营销话术。1T 级 MoE 即使 4-bit 量化也需要约 500GB\n"
            "  存储带宽支撑, 24GB 显存只有在把专家层全部 offload 到内存/SSD 时才能「动起来」,\n"
            "  此时吞吐会跌到个位数 token/s。\n"
            "- **常见误区**: 把「参数量」等同于「显存需求」。MoE 的激活参数只决定算力, 不决定显存,\n"
            "  显存看的是总参数与量化位宽。\n"
        ),
    },
    {
        "text": "传 DeepSeek 将在本月发布 V4, 并且把 671B 模型压缩到 7B 本地跑出同等效果",
        "models": ["deepseek-v3"],
        "rating": {**normalize_rating("insufficient"), "confidence": 35},
        "headline": "V3 证据链完整, 「7B 等效 671B」无任何一手证据支撑",
        "key_points": [
            "DeepSeek-V3 官方仓库与模型卡均可查证, 671B MoE 架构属实",
            "「本月发布 V4」在官方渠道(GitHub Release / 模型组织页)没有任何预告或提交痕迹",
            "「7B 等效 671B」违背当前公开的缩放规律, 属于典型的标题党表述",
            "原始传闻没有给出信源, 属于不可追溯的二手转述",
        ],
        "inquiry_angles": [
            "这条消息的最初发布者是谁? 有没有可点开的原始链接?",
            "V4 的发布时间是否有任何官方渠道(发布页/论文/API 文档)侧证?",
            "「同等效果」的评测集是什么? 是否公开可复现?",
        ],
        "sources": [
            {"kind": "hf", "label": "HuggingFace · deepseek-ai/DeepSeek-V3-Base",
             "url": "https://huggingface.co/deepseek-ai",
             "detail": "下载 1,204,880 · 更新 2026-08-11(无 V4 条目)"},
            {"kind": "github", "label": "GitHub · deepseek-ai/DeepSeek-V3",
             "url": "https://github.com/deepseek-ai/DeepSeek-V3",
             "detail": "★96,540 · Python · 最近推送 2026-10-06"},
            {"kind": "hf-miss", "label": "HuggingFace · 未检索到 deepseek-v4",
             "url": "https://huggingface.co/models?search=deepseek-v4",
             "detail": "官方模型组织下无同名条目, 这是判定「证据不足」的关键信号"},
        ],
        "report": (
            "- **V3 部分完全属实**: 仓库活跃度、模型卡参数、下载量三项数据都能在公开渠道核对。\n"
            "- **V4 发布日期无法证实**: 官方仓库的 Release 页与模型组织页均无预告。在开源社区,\n"
            "  真发布前通常会有 tokenizer / config 的提前提交痕迹, 目前一条都没有。\n"
            "- **「7B 等效 671B」不成立**: 这是把「蒸馏」与「等效」混为一谈。蒸馏模型可以在特定\n"
            "  任务上逼近教师模型, 但在长尾知识与复杂推理上差距会被显著放大。\n"
            "- **结论**: 这条消息属于「拿一个真实存在的模型, 编一个未来的发布日期, 再配一句反常识\n"
            "  的夸张结论」。可信度低, 建议等官方 Release 页更新。\n"
        ),
    },
]

# --- 3 轮经典问答历史 ------------------------------------------------------
DEMO_CHAT = [
    ("MoE 和稠密模型到底差在哪? 为什么大家都在做 MoE?",
     "核心差别在「一次推理激活多少参数」。\n\n"
     "- **稠密模型**: 每次推理都要跑完全部参数, 算力开销与总参数量线性相关。\n"
     "- **MoE(混合专家)**: 总参数很大, 但每个 token 只路由到少数几个专家(如 1T 总参数只激活 68B),\n"
     "  所以**算力按激活参数算, 容量按总参数算**。\n\n"
     "大家做 MoE 的三个直接动机:\n"
     "1. 同等推理成本下, 知识容量可以做得更大;\n"
     "2. 训练时专家可以并行, 更容易扩展;\n"
     "3. 推理侧只激活一部分权重, 单位 token 成本更低。\n\n"
     "代价是显存 —— MoE 的显存占用看**总参数**, 不看激活参数, 这也是为什么 1T 级模型\n"
     "很难在消费级显卡上跑。"),
    ("帮我判断一下: Qwen2.5-72B 和 DeepSeek-V3 该怎么选?",
     "看三个维度就够了:\n\n"
     "| 维度 | Qwen2.5-72B | DeepSeek-V3 |\n"
     "| --- | --- | --- |\n"
     "| 架构 | 稠密 | 671B MoE(激活约 37B) |\n"
     "| 部署门槛 | 4-bit 量化后约 40GB, 双卡 4090 可跑 | 需要多卡/大内存服务器 |\n"
     "| 中文与代码 | 中文强, 代码可用 | 代码与推理更强 |\n\n"
     "**结论**:\n"
     "- 自建、成本敏感、要私有化 → 选 Qwen2.5-72B,量化后单机可落地;\n"
     "- 追求效果、可以走 API 或有多卡 → 选 DeepSeek-V3;\n"
     "- 如果只是做应用层验证, 建议先用 API 跑通链路, 再决定要不要自建。"),
    ("现场演示时没有网络也没有 API Key, 怎么保证不翻车?",
     "三个动作就够了:\n\n"
     "1. **开启演示模式**: 点顶部「🎭 加载演示数据」,应用会切换到内置情报库,5 条精选资讯\n"
     "   + 2 份完整核验报告 + 3 轮问答历史立即就位,全程零网络请求。\n"
     "2. **切换本地模型**: 设置页把供应商指向 Ollama(`http://127.0.0.1:11434/v1`),\n"
     "   `qwen2.5:7b` 之类的本地权重不需要任何 Key。\n"
     "3. **演示完记得退出演示模式**: 点「退出演示」,演示数据会被清空,你自己攒的真实历史\n"
     "   一条都不会动 —— 演示数据和真实数据在库里是分开打标的。"),
]


def demo_verified_reports():
    """返回演示核验报告(供核验台在演示模式下直接出报告)。"""
    out = []
    for r in DEMO_VERIFY:
        item = dict(r)
        item["ok"] = True
        item["evidence"] = [f"{s['label']} — {s['detail']}" for s in r.get("sources", [])]
        out.append(item)
    return out


def pick_demo_report(text=""):
    """按关键词挑一份最贴近的演示报告(核验台演示模式下使用)。"""
    reports = demo_verified_reports()
    low = (text or "").lower()
    for r in reports:
        if any(m in low for m in r.get("models", [])):
            return r
    for kw, idx in (("qwen", 0), ("mistral", 0), ("deepseek", 1), ("v4", 1), ("7b", 1)):
        if kw in low:
            return reports[idx]
    return reports[0]


def load_demo_data():
    """写入演示历史(问答 3 轮 + 核验 2 条), 全部打 DEMO_TAG 标记。
    先清理已有演示标记记录, 确保多次加载幂等且不影响用户真实历史。
    """
    db_delete_tag(DEMO_TAG)
    for q, a in DEMO_CHAT:
        db_add("chat", q, a, tag=DEMO_TAG)
    for r in DEMO_VERIFY:
        payload = {k: v for k, v in r.items()}
        payload["ok"] = True
        db_add("verify", r["text"], json.dumps(payload, ensure_ascii=False), tag=DEMO_TAG)
    return demo_stats()


def clear_demo_data():
    """清除全部演示数据, 用户真实历史不受影响。"""
    removed = db_delete_tag(DEMO_TAG)
    return {"removed": removed, **demo_stats()}


def demo_stats():
    return {
        "radar": len(DEMO_RADAR),
        "models": len(DEMO_MODELS),
        "verify": len(DEMO_VERIFY),
        "chat": len(DEMO_CHAT),
        "verify_records": db_count(kind="verify", tag=DEMO_TAG),
        "chat_records": db_count(kind="chat", tag=DEMO_TAG),
    }
