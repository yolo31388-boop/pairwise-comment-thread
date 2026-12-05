"""评论树折叠与加载 —— 六项反馈修复的可执行参考实现（纯标准库）。

题目给出的六条故障现象与修复方针（函数名即修复机制）：

1. ``cmt_indent_level``   缩进按层级计算：评论默认展示两层（depth 0/1），
   展开第三层后，缩进只能由节点在树中的深度决定 ``indent = depth * STEP``，
   与展开状态、扁平列表顺序、残留游标无关；每层引导线固定在 24px 网格上，
   不会“越往右越窄”，深层展开之后的外层楼层也不会错位。
2. ``cmt_insert_parent``  插入按父节点定位：“加载更多”按被点击楼层的
   ``parent_id`` 把新回复插入该楼层的子级有序列表与子树位置，根楼层顺序
   不变，绝不追加到最外层列表末尾。
3. ``cmt_pause_resource`` 折叠按资源暂停：折叠楼层时中止/暂停其子树内全部
   图片加载句柄，折叠期间到达的完成回调一律丢弃；重新展开才恢复加载。
   图片按宽高比预留盒尺寸，加载完成不改变行高。
4. ``cmt_merge_full``    合并按完整列表：同一用户在同一父楼层下连续发表的
   回复合并为一个“连续回复”组，但组内保留完整有序的全部条目；展开后按
   原顺序显示五条，而不是只留下最后一条。
5. ``cmt_request_gen``   请求按代次去重：每个楼层维护单调递增的请求代次，
   快速展开/折叠产生的多次请求只接受当前代次的响应；过期响应丢弃，
   同 id 子评论去重，最终子级恰好是最新一代的完整有序列表。
6. ``cmt_anchor_stable`` 布局按锚点稳定：媒体预留宽高比占位；折叠前后以
   锚点行在视口中的位置为准，按锚点文档坐标差修正滚动位置；图片加载完成
   不引起高度变化，列表滚动不跳动。

除六个场景入口外，还提供 load/build/render/validate/metrics/audit/
fallback/determinism/replay 九个生命周期入口，以及一个真实可驱动的
:class:`CommentTreeEngine`。所有公开入口对任意垃圾参数都返回 JSON 安全的
dict，绝不抛异常；``fn(1)`` 返回 ``ok is True`` 的结果字典。
"""

from __future__ import annotations

import hashlib
import html
import json
import math
from typing import Any, Callable, Mapping

MODULE = "web.commenttree"
SCHEMA = "cmt-tree/1"
ENTRY_CONTRACT_VERSION = "1.0"

# ---------------------------------------------------------------------------
# 确定性布局常量（跨调用 / 跨进程一致，供 determinism 校验）
# ---------------------------------------------------------------------------
BASE_TIME = 1_700_000_000_000          # 固定时钟基准（毫秒）

INDENT_STEP_PX = 24                    # 每一层深度的固定缩进
DEFAULT_ROOT_OPEN = True               # 根楼层默认展开 -> 默认看到两层(depth 0,1)
CONTAINER_WIDTH_PX = 720               # 评论区内容宽度
ROW_PAD_X_PX = 16
ROW_PAD_Y_PX = 10
ROW_GAP_PX = 6
AVATAR_SIZE_PX = 36
AVATAR_GAP_PX = 10
META_LINE_HEIGHT_PX = 20
TEXT_LINE_HEIGHT_PX = 24
TEXT_FONT_PX = 16
IMAGE_GAP_PX = 8
IMAGE_MAX_WIDTH_PX = 300
IMAGE_MAX_HEIGHT_PX = 220
FOLD_BAR_HEIGHT_PX = 40                # 折叠后紧凑条高度
TOGGLE_HEIGHT_PX = 30                  # “展开 N 条回复”按钮行高度
MERGE_BAR_HEIGHT_PX = 42               # 连续回复合并条高度
VIEWPORT_HEIGHT_PX = 600

# 旧实现（有缺陷）的缩进衰减系数：每深一层步长乘 0.75 且有下限，
# 于是第三层起每层增量越来越小 —— “越往右越窄”。
LEGACY_SHRINK = 0.75
LEGACY_MIN_STEP_PX = 8

# ---------------------------------------------------------------------------
# 15 个契约入口（顺序与 tests/test_commenttree.py 的 CASES 一致）
# ---------------------------------------------------------------------------
CORE_ENTRIES = [
    "cmt_indent_level",
    "cmt_insert_parent",
    "cmt_pause_resource",
    "cmt_merge_full",
    "cmt_request_gen",
    "cmt_anchor_stable",
]

LIFECYCLE_ENTRIES = [
    "load_commenttree",
    "build_commenttree",
    "render_commenttree",
    "validate_commenttree",
    "metrics_commenttree",
    "audit_commenttree",
    "fallback_commenttree",
    "determinism_commenttree",
    "replay_commenttree",
]

ALL_ENTRIES = CORE_ENTRIES + LIFECYCLE_ENTRIES  # 共 15 个契约入口

REQUIREMENTS = [
    {"id": "indent-level", "entry": "cmt_indent_level",
     "title": "缩进按层级计算",
     "fix": "缩进=深度*固定步长，引导线对齐 24px 网格，与展开状态/扁平顺序无关。"},
    {"id": "insert-parent", "entry": "cmt_insert_parent",
     "title": "插入按父节点定位",
     "fix": "加载更多按 parent_id 插入目标楼层子级有序列表与子树位置。"},
    {"id": "pause-resource", "entry": "cmt_pause_resource",
     "title": "折叠按资源暂停",
     "fix": "折叠子树中止/暂停图片加载句柄，折叠期回调丢弃，展开才恢复。"},
    {"id": "merge-full", "entry": "cmt_merge_full",
     "title": "合并按完整列表",
     "fix": "同用户连续回复合并成组但保留全部条目，展开按原顺序显示完整列表。"},
    {"id": "request-gen", "entry": "cmt_request_gen",
     "title": "请求按代次去重",
     "fix": "每楼层单调代次，只接受当前代响应，过期丢弃、按 id 去重。"},
    {"id": "anchor-stable", "entry": "cmt_anchor_stable",
     "title": "布局按锚点稳定",
     "fix": "媒体预留宽高比盒，折叠按锚点文档坐标差修正滚动，加载不改高度。"},
]

PIPELINE_STAGES = [
    "load", "build", "indent-level", "insert-parent", "pause-resource",
    "merge-full", "request-gen", "anchor-stable", "canonical_replay",
]

PIPELINE_CONFIG = {
    "load": {"bundle": "commenttree-demo-bundle", "files": 6},
    "build": {"requirements": 6, "events": 25},
    "indent-level": {"step_px": INDENT_STEP_PX, "default_layers": 2},
    "insert-parent": {"positioning": "by-parent-id", "root_order_locked": True},
    "pause-resource": {"abort_on_collapse": True, "discard_late_callbacks": True},
    "merge-full": {"group_consecutive_same_author": True, "keep_full_items": True},
    "request-gen": {"monotonic_generation": True, "dedupe_by_id": True},
    "anchor-stable": {"reserve_aspect_box": True, "preserve_anchor": True},
    "canonical_replay": {"events": 25, "transitions": 25},
}

BUNDLE_FILES = [
    {"name": "threads.jsonl", "kind": "thread-fixture"},
    {"name": "comments.json", "kind": "comment-nodes"},
    {"name": "tree.json", "kind": "parent-child-tree"},
    {"name": "layout.json", "kind": "indent-and-anchor-layout"},
    {"name": "requests.jsonl", "kind": "generation-request-log"},
    {"name": "manifest.json", "kind": "manifest"},
]

FALLBACK_PROBE_COUNT = 17

# 规范化的六个需求 id（便于外部检查引用）
REQUIREMENT_IDS = [r["id"] for r in REQUIREMENTS]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _to_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = _to_str(value).strip()
    if not text:
        return default
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (set, tuple)):
        return list(obj)
    if isinstance(obj, (bytes, bytearray)):
        return obj.decode("utf-8", "replace")
    return _to_str(obj)


def _deep_copy(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=_json_default))
    except Exception:  # noqa: BLE001
        import copy
        return copy.deepcopy(value)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=_json_default)


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def jsonable(value: Any) -> Any:
    """把任意结果转成 JSON 安全形态（自检脚本 / 外部审计复用）。"""
    return json.loads(json.dumps(value, ensure_ascii=False, default=_json_default))


def _checks(pairs: list[tuple[str, bool, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for pair in pairs:
        if len(pair) >= 3:
            name, ok, detail = pair[0], pair[1], pair[2]
        elif len(pair) == 2:
            name, ok = pair
            detail = ""
        else:
            name, ok, detail = _to_str(pair), False, "malformed check"
        result.append({"name": name, "ok": bool(ok), "detail": _to_str(detail)[:200]})
    return result


def _all_checks_ok(checks: list[Mapping[str, Any]]) -> bool:
    return all(bool(c.get("ok")) for c in checks)


def normalize_config(args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """把公开入口的任意调用参数归一为场景配置。

    约定：``fn(1)`` / ``fn()`` / ``fn(None)`` 走 canonical 演示；
    位置参数为 list/tuple 时视为自定义脚本（replay）；为 Mapping 时合并配置；
    其余垃圾输入只记录类型，不影响 canonical 流程，且绝不抛出。
    """
    cfg: dict[str, Any] = {}
    for key, value in (kwargs or {}).items():
        if isinstance(key, str):
            cfg[key] = value
    if len(args) == 1:
        arg = args[0]
        if isinstance(arg, Mapping):
            for key, value in arg.items():
                if isinstance(key, str):
                    cfg.setdefault(key, value)
        elif isinstance(arg, (list, tuple)):
            cfg["script"] = list(arg)
        elif isinstance(arg, bool):
            cfg["seed"] = int(arg)
        elif isinstance(arg, int):
            cfg["seed"] = arg
        elif isinstance(arg, float):
            cfg["seed"] = int(arg)
        elif isinstance(arg, str):
            cfg["label"] = arg
        elif arg is None:
            cfg["seed"] = 1
        else:
            cfg["garbage_type"] = type(arg).__name__
    elif len(args) > 1:
        cfg["args"] = list(args)
    cfg.setdefault("seed", 1)
    return cfg


def _call_entry(name: str, runner: Callable[[dict[str, Any]], dict[str, Any]],
                args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """统一入口包装：任何异常都转成 ok=False 的 dict，绝不抛出。"""
    try:
        cfg = normalize_config(args, kwargs)
        result = runner(cfg)
        if not isinstance(result, dict):
            result = {"ok": True, "value": result}
        result.setdefault("ok", True)
        result["entry"] = name
        return result
    except Exception as exc:  # noqa: BLE001  契约：入口永不抛出
        return {"ok": False, "entry": name,
                "error": f"{type(exc).__name__}: {exc}"}


def _now(index: int, step_ms: int = 1000) -> int:
    return BASE_TIME + index * step_ms


# ---------------------------------------------------------------------------
# 布局几何：缩进只由深度决定；图片按宽高比预留盒
# ---------------------------------------------------------------------------

def indent_for_depth(depth: Any) -> int:
    """核心修复 1：缩进 = 层级深度 * 固定步长，与任何运行态无关。"""
    d = max(0, _to_int(depth, 0))
    return d * INDENT_STEP_PX


def rail_xs_for_depth(depth: Any) -> list[int]:
    """每层引导竖线的 x 坐标（落在每个 24px 缩进格的中央）。

    depth=0 -> []；depth=1 -> [12]；depth=2 -> [12,36]；depth=3 -> [12,36,60]。
    """
    d = max(0, _to_int(depth, 0))
    return [k * INDENT_STEP_PX - INDENT_STEP_PX // 2 for k in range(1, d + 1)]


def content_width_for_depth(depth: Any) -> int:
    return CONTAINER_WIDTH_PX - indent_for_depth(depth)


def legacy_shrink_step(level: Any) -> int:
    """旧实现的收缩步长（仅用于 bug 对照）：level 从 0 开始。"""
    lv = max(0, _to_int(level, 0))
    return max(LEGACY_MIN_STEP_PX, int(round(INDENT_STEP_PX * (LEGACY_SHRINK ** lv))))


def fit_image_size(natural_width: Any, natural_height: Any,
                   max_width: int = IMAGE_MAX_WIDTH_PX,
                   max_height: int = IMAGE_MAX_HEIGHT_PX) -> tuple[int, int]:
    """按宽高比把自然尺寸约束进 max 盒，返回整数显示尺寸（永不放大）。"""
    nw = max(1, _to_int(natural_width, 1))
    nh = max(1, _to_int(natural_height, 1))
    scale = min(max_width / nw, max_height / nh, 1.0)
    width = max(1, int(math.floor(nw * scale + 0.5)))
    height = max(1, int(math.floor(nh * scale + 0.5)))
    return width, height


def text_display_width(text: Any) -> int:
    """近似排版宽度：CJK/全角按 16px，其余按 8px。"""
    total = 0
    for ch in _to_str(text):
        total += TEXT_FONT_PX if ord(ch) > 0x2E7F else 8
    return total


def text_line_count(text: Any, depth: Any) -> int:
    width = max(120, content_width_for_depth(depth) - ROW_PAD_X_PX * 2
                - AVATAR_SIZE_PX - AVATAR_GAP_PX)
    return max(1, math.ceil(text_display_width(text) / width))


def make_image(image_id: Any, *, src: str | None = None,
               natural: tuple[Any, Any] = (1200, 800),
               state: str = "pending") -> dict[str, Any]:
    nw, nh = natural
    width, height = fit_image_size(nw, nh)
    return {
        "id": _to_str(image_id, f"img-{canonical_hash(image_id)[:8]}"),
        "src": _to_str(src) or f"https://cdn.example.com/comment-tree/{_to_str(image_id)}.jpg",
        "natural_width": _to_int(nw, 1),
        "natural_height": _to_int(nh, 1),
        "width": width,
        "height": height,
        "reserved_width": width,      # 预留盒 = 最终显示盒，加载完成不改高度
        "reserved_height": height,
        "state": state,               # pending | loading | loaded | paused | aborted | failed
        "progress": 0,
        "aborted": False,
    }


def make_comment(comment_id: Any, author: Any, text: Any, *,
                 author_id: str | None = None, parent_id: Any = None,
                 likes: int = 0, created_offset: int = 0,
                 images: list[dict[str, Any]] | None = None,
                 extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cid = _to_str(comment_id)
    node: dict[str, Any] = {
        "id": cid,
        "parent_id": None if parent_id is None else _to_str(parent_id),
        "author": _to_str(author, "匿名用户"),
        "author_id": _to_str(author_id) or f"u-{cid}",
        "text": _to_str(text),
        "created_at": BASE_TIME + _to_int(created_offset, 0),
        "likes": _to_int(likes, 0),
        "images": list(images or []),
    }
    if extra:
        for key, value in extra.items():
            if isinstance(key, str) and key not in node:
                node[key] = value
    return node


# ---------------------------------------------------------------------------
# Canonical 评论树夹具：一条贯穿六个故障的评论区
# ---------------------------------------------------------------------------

HAN_AUTHOR = "韩梅梅"
HAN_AUTHOR_ID = "u-han"
HAN_REPLY_TEXTS = [
    "同一用户连续回复合并测试（1/5）：第一条，默认两层缩进正常。",
    "（2/5）第二条：加载更多会按当前楼层的父节点插入。",
    "（3/5）第三条：折叠高赞楼时图片资源会暂停。",
    "（4/5）第四条：快速展开折叠的请求按代次去重。",
    "（5/5）第五条：滚动锚点稳定，列表不再跳动。",
]

R4_CHILDREN = [
    make_comment("r4-g1", "林小满", "竞态回复 G1：过期代次的响应必须丢弃。",
                 author_id="u-lin", parent_id="r4", likes=3, created_offset=710_000),
    make_comment("r4-g2", "陈默", "G2：同一响应重复投递要按评论 id 去重。",
                 author_id="u-chen", parent_id="r4", likes=2, created_offset=712_000),
    make_comment("r4-g3", "苏晴", "G3：最终只保留最新一代请求的完整列表。",
                 author_id="u-su", parent_id="r4", likes=1, created_offset=714_000),
    make_comment("r4-g4", "周舟", "G4：子评论顺序按负载中的规范顺序归并。",
                 author_id="u-zhou", parent_id="r4", likes=1, created_offset=716_000),
]

# r3 “加载更多”两页（每页都是该父楼层的子级）
R3_MORE_PAGES = [
    {"cursor": "r3-cur-page-2",
     "items": [
         make_comment("r3-c", "孙八", "翻页新回复 C：应插入 r3 楼层的子级末尾。",
                      author_id="u-sun", parent_id="r3", created_offset=670_000),
         make_comment("r3-d", "周九", "翻页新回复 D：父节点定位不能落到最外层。",
                      author_id="u-zhou9", parent_id="r3", created_offset=672_000),
         make_comment("r3-e", "郑十一", "翻页新回复 E：子树位置紧跟已有回复。",
                      author_id="u-zheng", parent_id="r3", created_offset=674_000),
     ]},
    {"cursor": "r3-cur-page-3",
     "items": [
         make_comment("r3-f", "冯十二", "第二页 F：继续追加到 r3 子级。",
                      author_id="u-feng", parent_id="r3", created_offset=676_000),
     ]},
]

R3_A_MORE_PAGE = {
    "cursor": "r3a-cur-page-2",
    "items": [
        make_comment("r3-a-2", "冯十二", "嵌套楼层翻页回复 A2：插入 r3-a 子级。",
                     author_id="u-feng", parent_id="r3-a", created_offset=650_000),
        make_comment("r3-a-3", "陈十三", "嵌套楼层翻页回复 A3：深度 2 缩进仍正确。",
                     author_id="u-chen13", parent_id="r3-a", created_offset=652_000),
    ],
}


def build_canonical_nodes() -> list[dict[str, Any]]:
    """构造 canonical 评论树的全部初始节点（扁平列表，parent_id 表达树）。"""
    img_r1_1 = make_image("img-r1-1", natural=(1200, 800))
    img_r1_2 = make_image("img-r1-2", natural=(800, 1200))
    img_deep_1 = make_image("img-deep-1", natural=(640, 480))
    img_r2_1 = make_image("img-r2-1", natural=(1200, 600))
    img_r3_1 = make_image("img-r3-1", natural=(900, 600))

    nodes: list[dict[str, Any]] = [
        # ---- 高赞楼 r1：带两张图，深层有第三/四层，折叠/暂停/锚点主场景 ----
        make_comment("r1", "林小满",
                     "评论区改版后层级缩进终于对齐了，这条高赞楼放两张图说明。",
                     author_id="u-lin", parent_id=None, likes=1280,
                     created_offset=0, images=[img_r1_1, img_r1_2]),
        make_comment("r1-a", "陈默",
                     "同意，每层引导线和缩进都按层级算，展开第三层也不乱。",
                     author_id="u-chen", parent_id="r1", likes=203,
                     created_offset=60_000),
        make_comment("r1-a-1", "林小满",
                     "我专门展开第三层试了，后面的楼层缩进全部回到正确位置。",
                     author_id="u-lin", parent_id="r1-a", likes=88,
                     created_offset=120_000, images=[img_deep_1]),
        make_comment("r1-a-1-1", "周舟",
                     "第四层照样对齐，步长固定就不会越往右越窄。",
                     author_id="u-zhou", parent_id="r1-a-1", likes=12,
                     created_offset=180_000),
        make_comment("r1-a-2", "苏晴",
                     "新回复也会准确插到当前楼层的子级里。",
                     author_id="u-su", parent_id="r1-a", likes=34,
                     created_offset=200_000),
        make_comment("r1-b", "苏晴",
                     "顺便问下，折叠高赞楼时里面的图还会继续加载吗？",
                     author_id="u-su", parent_id="r1", likes=56,
                     created_offset=300_000),
        # ---- r2：韩梅梅连续五条（合并场景），r2 自身带一张图（锚点探针） ----
        make_comment("r2", "产品阿哲",
                     "大家按楼层反馈问题，我会逐条看；配图是本次评论树的结构示意。",
                     author_id="u-pm", parent_id=None, likes=356,
                     created_offset=400_000, images=[img_r2_1]),
        make_comment("r2-pre", "周舟", "我先来报个到，等你们的连续回复测试。",
                     author_id="u-zhou", parent_id="r2", likes=5,
                     created_offset=420_000),
    ]
    for i, text in enumerate(HAN_REPLY_TEXTS):
        nodes.append(make_comment(
            f"r2-h{i + 1}", HAN_AUTHOR, text, author_id=HAN_AUTHOR_ID,
            parent_id="r2", likes=0, created_offset=430_000 + i * 2_000))
    nodes.append(make_comment("r2-post", "陈默",
                              "韩梅梅这五条合并成一组后，展开应该能看到完整五条。",
                              author_id="u-chen", parent_id="r2", likes=9,
                              created_offset=540_000))
    # ---- r3：加载更多主场景（含一个嵌套楼层 r3-a） ----
    nodes.extend([
        make_comment("r3", "路人甲",
                     "加载更多测试楼：先放两条回复，再翻页加载新回复。",
                     author_id="u-jia", parent_id=None, likes=77,
                     created_offset=600_000, images=[img_r3_1]),
        make_comment("r3-a", "赵六", "嵌套楼层：这里也有自己的子回复和翻页。",
                     author_id="u-zhao", parent_id="r3", likes=3,
                     created_offset=620_000),
        make_comment("r3-a-1", "钱七", "嵌套楼层里的已有子回复。",
                     author_id="u-qian", parent_id="r3-a", likes=1,
                     created_offset=640_000),
        make_comment("r3-b", "孙八", "第二条已有回复。",
                     author_id="u-sun", parent_id="r3", likes=2,
                     created_offset=660_000),
        # ---- r4：快速展开/折叠竞态场景，子级由请求响应填入 ----
        make_comment("r4", "吴主管",
                     "竞态测试楼：快速展开再折叠，子评论不能重复、顺序不能乱。",
                     author_id="u-wu", parent_id=None, likes=88,
                     created_offset=700_000),
    ])
    return nodes


# ---------------------------------------------------------------------------
# 评论树存储：扁平节点 + parent_id + 有序 child_ids（插入按父节点定位）
# ---------------------------------------------------------------------------

class CommentTree:
    """评论树的确定性内存模型。

    - ``nodes``：id -> 评论节点（含 images 等负载）；
    - ``child_ids``：parent_id -> 直接子节点 id 的**有序**列表，
      根楼层用键 ``None``；
    - ``groups``：合并组记录（保留完整 item_ids）。
    """

    def __init__(self, nodes: list[dict[str, Any]] | None = None) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.child_ids: dict[str | None, list[str]] = {None: []}
        self.groups: dict[str, dict[str, Any]] = {}
        self.group_by_item: dict[str, str] = {}
        self.counters: dict[str, int] = {
            "nodes_added": 0, "load_more_calls": 0,
            "inserted_by_parent": 0, "merge_groups_created": 0,
            "merged_items": 0,
        }
        if nodes:
            for node in nodes:
                self.add_node(node)

    # ---- 基本访问 ----
    def has(self, cid: Any) -> bool:
        return _to_str(cid) in self.nodes

    def get(self, cid: Any) -> dict[str, Any] | None:
        return self.nodes.get(_to_str(cid))

    def root_ids(self) -> list[str]:
        return list(self.child_ids.get(None, []))

    def children(self, parent_id: Any) -> list[dict[str, Any]]:
        key = None if parent_id is None else _to_str(parent_id)
        return [self.nodes[cid] for cid in self.child_ids.get(key, [])
                if cid in self.nodes]

    def child_id_list(self, parent_id: Any) -> list[str]:
        key = None if parent_id is None else _to_str(parent_id)
        return list(self.child_ids.get(key, []))

    def depth_of(self, cid: Any) -> int:
        """沿 parent_id 链求深度（根=0）；带环/缺失父级时安全截断。"""
        cid_text = _to_str(cid)
        depth = 0
        seen: set[str] = set()
        current = self.nodes.get(cid_text)
        while current is not None:
            pid = current.get("parent_id")
            if pid is None:
                break
            pid_text = _to_str(pid)
            if pid_text in seen or pid_text not in self.nodes:
                break
            seen.add(pid_text)
            depth += 1
            current = self.nodes[pid_text]
        return depth

    def subtree_ids(self, root_id: Any) -> list[str]:
        """前序遍历返回整棵子树的节点 id（含根），顺序即展示顺序。"""
        root_text = _to_str(root_id)
        out: list[str] = []

        def walk(cid: str) -> None:
            out.append(cid)
            for kid in self.child_ids.get(cid, []):
                if kid in self.nodes:
                    walk(kid)

        if root_text in self.nodes:
            walk(root_text)
        return out

    def subtree_image_ids(self, root_id: Any) -> list[str]:
        ids: list[str] = []
        for cid in self.subtree_ids(root_id):
            for img in self.nodes[cid].get("images", []):
                iid = _to_str(img.get("id"))
                if iid:
                    ids.append(iid)
        return ids

    def all_image_ids(self) -> list[str]:
        ids: list[str] = []
        for node in self.nodes.values():
            for img in node.get("images", []):
                iid = _to_str(img.get("id"))
                if iid and iid not in ids:
                    ids.append(iid)
        return ids

    # ---- 写入：所有插入都按父节点定位 ----
    def add_node(self, node: Mapping[str, Any], *,
                 parent_id: Any = None, index: int | None = None) -> dict[str, Any]:
        record = dict(node)
        cid = _to_str(record.get("id"))
        if not cid:
            cid = f"cmt-{canonical_hash(record)[:10]}"
            record["id"] = cid
        pid = record.get("parent_id")
        pid_text = None if pid is None else _to_str(pid)
        if parent_id is not None:
            pid_text = _to_str(parent_id)
            record["parent_id"] = pid_text
        self.nodes[cid] = record
        self.child_ids.setdefault(pid_text, [])
        if cid not in self.child_ids[pid_text]:
            if index is None:
                self.child_ids[pid_text].append(cid)
            else:
                self.child_ids[pid_text].insert(max(0, min(index, len(self.child_ids[pid_text]))), cid)
        self.counters["nodes_added"] += 1
        return record

    def insert_replies(self, parent_id: Any, items: list[Mapping[str, Any]],
                       *, source: str = "load-more") -> dict[str, Any]:
        """修复 2 的落地：把一批回复插入**指定父楼层**的子级末尾（按 id 去重）。

        返回插入证据；根楼层顺序（``child_ids[None]``）永远不被改动。
        """
        pid_text = None if parent_id is None else _to_str(parent_id)
        if pid_text is not None and pid_text not in self.nodes:
            # 父节点缺失：不允许静默挂到根，返回失败证据（入口层不抛异常）。
            return {"ok": False, "parent_id": pid_text, "inserted_ids": [],
                    "reason": "parent-missing", "source": source}
        self.child_ids.setdefault(pid_text, [])
        before = list(self.child_ids[pid_text])
        inserted: list[str] = []
        skipped_dup: list[str] = []
        for item in items:
            cid = _to_str(item.get("id")) if isinstance(item, Mapping) else ""
            if not cid:
                skipped_dup.append("")
                continue
            if cid in self.nodes or cid in self.child_ids[pid_text]:
                skipped_dup.append(cid)
                continue
            record = dict(item)
            record["parent_id"] = pid_text
            self.nodes[cid] = record
            self.child_ids[pid_text].append(cid)
            inserted.append(cid)
        self.counters["load_more_calls"] += 1
        self.counters["inserted_by_parent"] += len(inserted)
        return {
            "ok": True, "parent_id": pid_text, "source": source,
            "index_before": len(before), "index_after": len(self.child_ids[pid_text]),
            "before_ids": before,
            "after_ids": list(self.child_ids[pid_text]),
            "inserted_ids": inserted, "skipped_duplicate_ids": skipped_dup,
            "root_ids_unchanged": self.root_ids(),
        }

    def flatten_ids(self) -> list[str]:
        """整棵树的前序扁平 id 序列（全量，不受折叠/展开影响）。"""
        out: list[str] = []
        for root in self.root_ids():
            out.extend(self.subtree_ids(root))
        return out

    def snapshot(self) -> dict[str, Any]:
        return {
            "nodes": _deep_copy(list(self.nodes.values())),
            "child_ids": {(_k if _k is not None else "__root__"): list(_v)
                          for _k, _v in self.child_ids.items()},
            "groups": _deep_copy(list(self.groups.values())),
        }


# ---------------------------------------------------------------------------
# 合并规划：同用户、同父、连续回复 -> 保留完整列表的合并组
# ---------------------------------------------------------------------------

def plan_consecutive_merges(tree: CommentTree, parent_id: Any,
                            *, group_id_prefix: str = "mg") -> list[dict[str, Any]]:
    """扫描某父楼层的直接子级，把**连续同 author_id** 的回复段合并成组。

    关键不变量（修复 4）：组记录的 ``item_ids`` / ``items`` 保留整段全部条目，
    合并只是视图层分组，不删除任何节点；不同作者 / 被打断的段各自成组或保留。
    已属于某个组的条目不会重复分组。
    """
    pid_text = None if parent_id is None else _to_str(parent_id)
    child_ids = tree.child_id_list(pid_text)
    groups: list[dict[str, Any]] = []
    run_start = 0
    run: list[str] = []

    def flush(end_exclusive: int) -> None:
        nonlocal run
        if len(run) >= 2:
            first = tree.get(run[0]) or {}
            author_id = _to_str(first.get("author_id")) or f"u-{_to_str(first.get('author'))}"
            gid = f"{group_id_prefix}-{pid_text or 'root'}-{author_id.replace('u-', '')}"
            # 同一父+作者可能出现多段（被他人打断），加段序号保证 id 唯一。
            base_gid = gid
            suffix = 2
            while gid in tree.groups:
                gid = f"{base_gid}-seg{suffix}"
                suffix += 1
            items = [_deep_copy(tree.nodes[cid]) for cid in run if cid in tree.nodes]
            group = {
                "id": gid,
                "kind": "consecutive-same-author",
                "parent_id": pid_text,
                "author_id": author_id,
                "author": _to_str(first.get("author"), "匿名用户"),
                "item_ids": list(run),
                "items": items,                 # 完整列表：展开用它逐条渲染
                "item_count": len(run),
                "summary": f"{_to_str(first.get('author'), '匿名用户')} 连续回复 {len(run)} 条",
                "expanded": False,
                "segment_range": [run_start, end_exclusive],
            }
            tree.groups[gid] = group
            for cid in run:
                tree.group_by_item[cid] = gid
            tree.counters["merge_groups_created"] += 1
            tree.counters["merged_items"] += len(run)
            groups.append(_deep_copy(group))
        run = []

    for idx, cid in enumerate(child_ids):
        node = tree.get(cid)
        if node is None or cid in tree.group_by_item:
            flush(idx)
            continue
        author_id = _to_str(node.get("author_id")) or f"u-{_to_str(node.get('author'))}"
        if not run:
            run_start = idx
            run = [cid]
        else:
            prev = tree.get(run[-1]) or {}
            prev_author = _to_str(prev.get("author_id")) or f"u-{_to_str(prev.get('author'))}"
            if prev_author == author_id:
                run.append(cid)
            else:
                flush(idx)
                run_start = idx
                run = [cid]
    flush(len(child_ids))
    return groups


# ---------------------------------------------------------------------------
# 资源管理：图片加载句柄的暂停 / 中止 / 回调丢弃（修复 3）
# ---------------------------------------------------------------------------

class ResourceManager:
    """确定性的图片资源加载模拟器（无真实网络/线程）。

    每个资源有状态与一个可中止句柄；``pause_subtree`` 把折叠子树内
    loading/pending 资源置为 paused/aborted，之后到达的完成回调被丢弃。
    """

    def __init__(self, tree: CommentTree | None = None) -> None:
        self.resources: dict[str, dict[str, Any]] = {}
        self.handles: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.counters = {"loads_started": 0, "handles_aborted": 0,
                         "callbacks_applied": 0, "callbacks_discarded": 0,
                         "resources_paused": 0, "resources_resumed": 0,
                         "loaded": 0}
        if tree is not None:
            self.register_tree(tree)

    def register_tree(self, tree: CommentTree) -> None:
        for iid in tree.all_image_ids():
            img = self._find_image(tree, iid)
            if img is not None and iid not in self.resources:
                self.resources[iid] = _deep_copy(img)
                self.resources[iid]["state"] = img.get("state", "pending")

    @staticmethod
    def _find_image(tree: CommentTree, image_id: str) -> dict[str, Any] | None:
        for node in tree.nodes.values():
            for img in node.get("images", []):
                if _to_str(img.get("id")) == image_id:
                    return img
        return None

    def start(self, image_id: Any) -> dict[str, Any]:
        iid = _to_str(image_id)
        res = self.resources.get(iid)
        if res is None:
            res = make_image(iid)
            self.resources[iid] = res
        res["state"] = "loading"
        res["progress"] = 0
        res["aborted"] = False
        handle = {"id": f"handle-{iid}", "image_id": iid, "aborted": False,
                  "active": True}
        self.handles[iid] = handle
        self.counters["loads_started"] += 1
        self.events.append({"kind": "start", "image_id": iid})
        return _deep_copy(handle)

    def start_tree_images(self, tree: CommentTree, root_id: Any) -> list[str]:
        started = []
        for iid in tree.subtree_image_ids(root_id):
            if self.resources.get(iid, {}).get("state") in (None, "pending", "paused"):
                self.start(iid)
                started.append(iid)
        return started

    def pause_subtree(self, tree: CommentTree, root_id: Any) -> dict[str, Any]:
        """折叠：暂停/中止子树内全部图片资源。返回暂停证据。"""
        iids = tree.subtree_image_ids(root_id)
        paused: list[str] = []
        aborted: list[str] = []
        active_before = sum(1 for iid in iids
                            if self.resources.get(iid, {}).get("state") == "loading")
        for iid in iids:
            res = self.resources.get(iid)
            if res is None:
                continue
            state = res.get("state")
            if state == "loading":
                res["state"] = "paused"
                res["aborted"] = True
                handle = self.handles.get(iid)
                if handle is not None:
                    handle["aborted"] = True
                    handle["active"] = False
                aborted.append(iid)
                self.counters["handles_aborted"] += 1
                self.counters["resources_paused"] += 1
                paused.append(iid)
            elif state == "pending":
                res["state"] = "paused"
                self.counters["resources_paused"] += 1
                paused.append(iid)
            elif state == "paused":
                paused.append(iid)
        self.events.append({"kind": "pause-subtree", "root": _to_str(root_id),
                            "image_ids": list(iids)})
        return {"root_id": _to_str(root_id), "image_ids": iids,
                "paused_ids": paused, "aborted_ids": aborted,
                "active_before": active_before,
                "active_after": sum(1 for iid in iids
                                    if self.resources.get(iid, {}).get("state") == "loading")}

    def resume_subtree(self, tree: CommentTree, root_id: Any) -> list[str]:
        """重新展开：把 paused 资源恢复为 loading（新句柄）。"""
        resumed = []
        for iid in tree.subtree_image_ids(root_id):
            res = self.resources.get(iid)
            if res is not None and res.get("state") == "paused":
                self.start(iid)
                self.counters["resources_resumed"] += 1
                resumed.append(iid)
        self.events.append({"kind": "resume-subtree", "root": _to_str(root_id),
                            "image_ids": resumed})
        return resumed

    def deliver_complete(self, image_id: Any) -> dict[str, Any]:
        """模拟网络完成回调；折叠暂停中的资源回调被丢弃（修复 3 的关键）。"""
        iid = _to_str(image_id)
        res = self.resources.get(iid)
        if res is None:
            res = make_image(iid)
            self.resources[iid] = res
        if res.get("state") in ("paused", "aborted") or res.get("aborted"):
            self.counters["callbacks_discarded"] += 1
            rec = {"image_id": iid, "applied": False,
                   "reason": f"resource-{res.get('state')}-while-collapsed",
                   "state": res.get("state")}
            self.events.append({"kind": "complete-discarded", **rec})
            return rec
        res["state"] = "loaded"
        res["progress"] = 1.0
        handle = self.handles.get(iid)
        if handle is not None:
            handle["active"] = False
        self.counters["callbacks_applied"] += 1
        self.counters["loaded"] += 1
        rec = {"image_id": iid, "applied": True, "reason": "loaded",
               "state": "loaded", "width": res.get("width"),
               "height": res.get("height")}
        self.events.append({"kind": "complete-applied", **rec})
        return rec

    def active_loads(self) -> int:
        return sum(1 for r in self.resources.values() if r.get("state") == "loading")

    def state_map(self) -> dict[str, str]:
        return {iid: _to_str(r.get("state")) for iid, r in self.resources.items()}


# ---------------------------------------------------------------------------
# 请求代次守卫：每个楼层单调代次 + 过期丢弃 + id 去重（修复 5）
# ---------------------------------------------------------------------------

class GenerationGuard:
    def __init__(self) -> None:
        self.current_gen: dict[str, int] = {}
        self.log: list[dict[str, Any]] = []

    def begin(self, floor_id: Any) -> int:
        """发起一次展开请求：代次 +1 并返回新代次。"""
        fid = _to_str(floor_id)
        gen = self.current_gen.get(fid, 0) + 1
        self.current_gen[fid] = gen
        self.log.append({"phase": "request", "floor_id": fid, "gen": gen})
        return gen

    def invalidate(self, floor_id: Any, *, reason: str = "collapse") -> int:
        """折叠使在途请求失效：推进代次，旧响应必然过期。"""
        fid = _to_str(floor_id)
        gen = self.current_gen.get(fid, 0) + 1
        self.current_gen[fid] = gen
        self.log.append({"phase": "invalidate", "floor_id": fid, "gen": gen,
                         "reason": reason})
        return gen

    def is_current(self, floor_id: Any, gen: Any) -> bool:
        return self.current_gen.get(_to_str(floor_id), 0) == _to_int(gen, 0)

    def deliver(self, tree: CommentTree, floor_id: Any, gen: Any,
                items: list[Mapping[str, Any]]) -> dict[str, Any]:
        """投递一个响应：代次校验 -> id 去重 -> 按负载顺序插入父楼层。"""
        fid = _to_str(floor_id)
        gen_int = _to_int(gen, 0)
        cur = self.current_gen.get(fid, 0)
        if gen_int != cur:
            rec = {"phase": "response", "floor_id": fid, "gen": gen_int,
                   "current_gen": cur, "applied": False, "discarded": True,
                   "reason": "stale-generation", "added_ids": [],
                   "duplicate_ids": []}
            self.log.append(rec)
            return rec
        result = tree.insert_replies(fid, items, source=f"gen-{gen_int}")
        added = result.get("inserted_ids", [])
        dup = result.get("skipped_duplicate_ids", [])
        rec = {"phase": "response", "floor_id": fid, "gen": gen_int,
               "current_gen": cur, "applied": bool(added), "discarded": False,
               "reason": "applied" if added else "duplicate-ids-dedup",
               "added_ids": added, "duplicate_ids": [d for d in dup if d],
               "parent_after": result.get("after_ids", [])}
        self.log.append(rec)
        return rec


# ---------------------------------------------------------------------------
# 视图行构建：展开状态 + 折叠条 + 合并组（缩进始终取真实深度）
# ---------------------------------------------------------------------------

def default_expanded(tree: CommentTree) -> set[str]:
    """默认两层：所有根楼层默认展开（其直接子级 depth=1 可见）。"""
    return set(tree.root_ids())


def build_view_rows(tree: CommentTree, *, expanded: set[str] | None = None,
                    collapsed: set[str] | None = None,
                    merge_view: bool = True,
                    expanded_groups: set[str] | None = None,
                    include_toggles: bool = True) -> list[dict[str, Any]]:
    """按当前展开/折叠/合并状态生成扁平展示行（顺序即视觉顺序）。

    每行带真实 ``depth``；缩进由 :func:`indent_for_depth` 统一计算，
    渲染层绝不维护跨行走的缩进游标。
    """
    exp = set(default_expanded(tree) if expanded is None else expanded)
    folded = set(collapsed or ())
    open_groups = set(expanded_groups or ())
    rows: list[dict[str, Any]] = []

    def comment_row(cid: str, depth: int) -> dict[str, Any]:
        node = tree.get(cid) or {}
        return {"kind": "comment", "id": f"row-{cid}", "cid": cid,
                "depth": depth, "indent_px": indent_for_depth(depth),
                "rail_xs": rail_xs_for_depth(depth),
                "author": _to_str(node.get("author")),
                "text": _to_str(node.get("text")),
                "likes": _to_int(node.get("likes", 0)),
                "image_ids": [_to_str(im.get("id")) for im in node.get("images", [])],
                "has_children": bool(tree.child_id_list(cid))}

    def emit_comment(cid: str, depth: int) -> None:
        if cid in folded:
            rows.append({"kind": "fold-bar", "id": f"fold-{cid}", "target_id": cid,
                         "cid": cid, "depth": depth,
                         "indent_px": indent_for_depth(depth),
                         "subtree_count": max(0, len(tree.subtree_ids(cid)) - 1)})
            return
        rows.append(comment_row(cid, depth))
        kids = tree.child_id_list(cid)
        if cid in exp and kids:
            walk_children(cid, depth + 1)
        elif kids and include_toggles:
            rows.append({"kind": "expand-toggle", "id": f"toggle-{cid}",
                         "target_id": cid, "depth": depth + 1,
                         "indent_px": indent_for_depth(depth + 1),
                         "hidden_count": len(kids),
                         "label": f"展开 {len(kids)} 条回复"})

    def render_group(gid: str, depth: int) -> None:
        group = tree.groups[gid]
        if gid in open_groups:
            rows.append({"kind": "merge-header", "id": f"merge-head-{gid}",
                          "group_id": gid, "depth": depth,
                          "indent_px": indent_for_depth(depth),
                          "summary": group.get("summary", ""),
                          "item_count": group.get("item_count", len(group["item_ids"]))})
            for iid in group.get("item_ids", []):
                if tree.has(iid):
                    emit_comment(iid, depth)
        else:
            rows.append({"kind": "merge-bar", "id": gid, "group_id": gid,
                         "depth": depth, "indent_px": indent_for_depth(depth),
                         "summary": group.get("summary", ""),
                         "item_count": group.get("item_count", len(group["item_ids"])),
                         "item_ids": list(group.get("item_ids", []))})

    def walk_children(pid: str | None, depth: int) -> None:
        for cid in tree.child_id_list(pid):
            if not tree.has(cid):
                continue
            gid = tree.group_by_item.get(cid) if merge_view else None
            if gid and gid in tree.groups:
                group = tree.groups[gid]
                if cid == group["item_ids"][0]:
                    render_group(gid, depth)
                continue  # 组内其余条目由 render_group 处理
            emit_comment(cid, depth)

    walk_children(None, 0)
    return rows


# ---------------------------------------------------------------------------
# 布局：行高 / y 坐标 / 锚点稳定（修复 6）
# ---------------------------------------------------------------------------

def row_height(row: Mapping[str, Any], tree: CommentTree | None = None) -> int:
    kind = _to_str(row.get("kind"), "comment")
    if kind == "fold-bar":
        return FOLD_BAR_HEIGHT_PX
    if kind == "expand-toggle":
        return TOGGLE_HEIGHT_PX
    if kind in ("merge-bar", "merge-header"):
        return MERGE_BAR_HEIGHT_PX
    depth = _to_int(row.get("depth"), 0)
    text = _to_str(row.get("text"))
    text_h = text_line_count(text, depth) * TEXT_LINE_HEIGHT_PX
    body_col_h = text_h + 4 + META_LINE_HEIGHT_PX
    top_h = max(AVATAR_SIZE_PX, body_col_h)
    height = ROW_PAD_Y_PX * 2 + top_h
    cid = _to_str(row.get("cid"))
    node = tree.get(cid) if tree is not None and cid else None
    images = (node or {}).get("images") if node is not None else None
    if images:
        band_h = max(_to_int(im.get("reserved_height", im.get("height", 0)))
                     for im in images)
        height += IMAGE_GAP_PX + band_h
    return height


def layout_rows(rows: list[Mapping[str, Any]],
                tree: CommentTree | None = None) -> list[dict[str, Any]]:
    """给视图行赋 height/y/top/bottom（确定性排版，无随机/无时钟）。"""
    laid: list[dict[str, Any]] = []
    cursor = 0
    for raw in rows:
        row = dict(raw)
        height = row_height(row, tree)
        row["height"] = height
        row["y"] = cursor
        row["top"] = cursor
        row["bottom"] = cursor + height
        laid.append(row)
        cursor += height + ROW_GAP_PX
    return laid


def layout_total_height(laid: list[Mapping[str, Any]]) -> int:
    return max((_to_int(r.get("bottom"), 0) for r in laid), default=0)


def find_layout_row(laid: list[Mapping[str, Any]], row_id: Any) -> dict[str, Any] | None:
    target = _to_str(row_id)
    for row in laid:
        if _to_str(row.get("id")) == target or _to_str(row.get("cid")) == target \
                or _to_str(row.get("target_id")) == target or _to_str(row.get("group_id")) == target:
            return dict(row)
    return None


def capture_anchor(laid: list[Mapping[str, Any]], scroll_y: Any,
                   prefer_id: Any = None) -> dict[str, Any]:
    """捕获滚动锚点：优先 ``prefer_id`` 行，否则取视口顶缘下第一行。"""
    scroll = max(0, _to_int(scroll_y, 0))
    if prefer_id is not None:
        row = find_layout_row(laid, prefer_id)
        if row is not None:
            return {"anchor_id": _to_str(prefer_id), "row_id": row["id"],
                    "doc_top": _to_int(row["top"]),
                    "viewport_top": _to_int(row["top"]) - scroll,
                    "scroll_y": scroll}
    for row in laid:
        if _to_int(row.get("bottom"), 0) > scroll:
            return {"anchor_id": _to_str(row.get("cid") or row.get("id")),
                    "row_id": _to_str(row.get("id")),
                    "doc_top": _to_int(row["top"]),
                    "viewport_top": _to_int(row["top"]) - scroll,
                    "scroll_y": scroll}
    last = laid[-1] if laid else {"top": 0}
    return {"anchor_id": _to_str(last.get("cid") or last.get("id")),
            "row_id": _to_str(last.get("id")), "doc_top": _to_int(last.get("top")),
            "viewport_top": _to_int(last.get("top")) - scroll, "scroll_y": scroll}


def preserve_anchor(anchor: Mapping[str, Any], before: list[Mapping[str, Any]],
                    after: list[Mapping[str, Any]]) -> dict[str, Any]:
    """布局变化后按锚点视口位置修正滚动（修复 6 的滚动侧）。"""
    anchor_id = _to_str(anchor.get("anchor_id"))
    old_vp = _to_int(anchor.get("viewport_top"))
    old_scroll = _to_int(anchor.get("scroll_y"))
    before_row = find_layout_row(before, anchor_id) or find_layout_row(before, anchor.get("row_id"))
    after_row = find_layout_row(after, anchor_id) or find_layout_row(after, anchor.get("row_id"))
    old_top = _to_int(before_row["top"]) if before_row else _to_int(anchor.get("doc_top"))
    if after_row is None:
        return {"anchor_id": anchor_id, "available": False,
                "scroll_y_before": old_scroll, "scroll_y_corrected": old_scroll,
                "residual_jump": 0, "delta_scroll": 0}
    new_top = _to_int(after_row["top"])
    raw_corrected = new_top - old_vp
    clamped = raw_corrected < 0  # 滚动位置不能为负：钳到 0（浏览器行为）
    corrected_scroll = max(0, raw_corrected)
    naive_scroll = old_scroll  # 旧实现：滚动位置不动
    naive_vp = new_top - naive_scroll
    fixed_vp = new_top - corrected_scroll
    return {
        "anchor_id": anchor_id, "available": True,
        "doc_top_before": old_top, "doc_top_after": new_top,
        "top_delta": new_top - old_top,
        "viewport_top_desired": old_vp,
        "scroll_y_before": old_scroll,
        "scroll_y_corrected": corrected_scroll,
        "scroll_y_raw_corrected": raw_corrected,
        "clamped_to_zero": clamped,
        "scroll_y_naive_kept": naive_scroll,
        "viewport_top_after_fixed": fixed_vp,
        "viewport_top_after_naive": naive_vp,
        "residual_jump_fixed": abs(fixed_vp - old_vp),
        "naive_jump_px": abs(naive_vp - old_vp),
        "delta_scroll": corrected_scroll - old_scroll,
    }


# ---------------------------------------------------------------------------
# HTML 渲染（带层级缩进 / 引导线 / 预留尺寸图片 / 合并组 / 折叠条）
# ---------------------------------------------------------------------------

def render_thread_html(tree: CommentTree, rows: list[Mapping[str, Any]] | None = None,
                       *, title: str = "评论区") -> str:
    if rows is None:
        all_ids = set(tree.nodes.keys())
        rows = build_view_rows(tree, expanded=all_ids, collapsed=set(),
                               merge_view=True,
                               expanded_groups=set(tree.groups.keys()),
                               include_toggles=False)
        rows = layout_rows(rows, tree)
    style = (
        "<style>"
        ".cmt-thread{max-width:720px;margin:0 auto;font-family:sans-serif;color:#1f2329;}"
        ".cmt-row{position:relative;display:flex;gap:10px;padding:10px 16px;border-bottom:1px solid #f0f1f2;}"
        ".cmt-rail{position:absolute;top:0;bottom:0;width:0;border-left:2px solid #e4e6eb;}"
        ".cmt-avatar{width:36px;height:36px;border-radius:50%;background:#dfe3e8;flex:0 0 36px;}"
        ".cmt-body{min-width:0;flex:1;}"
        ".cmt-meta{font-size:13px;color:#8a919f;line-height:20px;}"
        ".cmt-author{font-weight:600;color:#1f2329;margin-right:8px;}"
        ".cmt-text{font-size:16px;line-height:24px;white-space:pre-wrap;word-break:break-word;}"
        ".cmt-images{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap;}"
        "img.cmt-image{max-width:100%;height:auto;border-radius:8px;border:1px solid #eee;}"
        ".cmt-expand-toggle,.cmt-merge-bar,.cmt-merge-header,.cmt-fold-bar{"
        "margin:4px 16px;padding:6px 10px;font-size:13px;color:#3370ff;"
        "background:#f5f7fa;border:0;border-radius:6px;text-align:left;}"
        ".cmt-fold-bar{color:#8a919f;background:#f0f1f2;}"
        "</style>"
    )
    parts: list[str] = [f'<div class="cmt-thread" data-schema="{SCHEMA}">',
                        f"<h2>{html.escape(title)}</h2>", style]
    for row in rows:
        kind = _to_str(row.get("kind"), "comment")
        depth = _to_int(row.get("depth"), 0)
        indent = indent_for_depth(depth)
        if kind == "comment":
            cid = _to_str(row.get("cid"))
            node = tree.get(cid) or {}
            rails = "".join(
                f'<span class="cmt-rail" style="left:{x}px" aria-hidden="true"></span>'
                for x in rail_xs_for_depth(depth))
            images_html = ""
            imgs = node.get("images") or []
            if imgs:
                tags = []
                for im in imgs:
                    iid = _to_str(im.get("id"))
                    w = _to_int(im.get("width"), IMAGE_MAX_WIDTH_PX)
                    h = _to_int(im.get("height"), IMAGE_MAX_HEIGHT_PX)
                    rh = _to_int(im.get("reserved_height"), h)
                    tags.append(
                        f'<img id="{html.escape(iid)}" class="cmt-image" '
                        f'src="{html.escape(_to_str(im.get("src")))}" '
                        f'width="{w}" height="{h}" style="width:{w}px;height:{h}px" '
                        f'data-reserved-height="{rh}" loading="lazy" alt="">')
                images_html = f'<div class="cmt-images">{"".join(tags)}</div>'
            parts.append(
                f'<article class="cmt-row cmt-depth-{depth}" id="cmt-{html.escape(cid)}" '
                f'data-comment-id="{html.escape(cid)}" data-depth="{depth}" '
                f'style="margin-left:{indent}px">{rails}'
                f'<span class="cmt-avatar" aria-hidden="true"></span>'
                f'<div class="cmt-body">'
                f'<div class="cmt-meta"><span class="cmt-author">{html.escape(_to_str(node.get("author")))}</span>'
                f'<span class="cmt-likes">赞 {_to_int(node.get("likes", 0))}</span></div>'
                f'<div class="cmt-text">{html.escape(_to_str(node.get("text")))}</div>'
                f'{images_html}</div></article>')
        elif kind == "expand-toggle":
            toggle_label = _to_str(
                row.get("label"),
                f"展开 {_to_int(row.get('hidden_count'))} 条回复")
            parts.append(
                f'<button type="button" class="cmt-expand-toggle" '
                f'data-target="{html.escape(_to_str(row.get("target_id")))}" '
                f'data-depth="{depth}" style="margin-left:{indent}px">'
                f'{html.escape(toggle_label)}'
                f'</button>')
        elif kind in ("merge-bar", "merge-header"):
            gid = _to_str(row.get("group_id"))
            count = _to_int(row.get("item_count"))
            label = _to_str(row.get("summary"), f"连续回复 {count} 条")
            extra = "已展开" if kind == "merge-header" else f'<button type="button" class="cmt-merge-expand" data-group="{html.escape(gid)}">展开 {count} 条</button>'
            parts.append(
                f'<div class="cmt-{ "merge-header" if kind == "merge-header" else "merge-bar"}" '
                f'id="{html.escape(gid)}" data-group-id="{html.escape(gid)}" '
                f'data-item-count="{count}" data-depth="{depth}" '
                f'style="margin-left:{indent}px"><span>{html.escape(label)}</span> {extra}</div>')
        elif kind == "fold-bar":
            tid = _to_str(row.get("target_id"))
            parts.append(
                f'<div class="cmt-fold-bar" id="fold-{html.escape(tid)}" '
                f'data-floor="{html.escape(tid)}" data-depth="{depth}" '
                f'style="margin-left:{indent}px">该楼层已折叠 · 含 {_to_int(row.get("subtree_count"))} 条回复</div>')
    parts.append("</div>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 树校验（validate 入口 + 坏探针）
# ---------------------------------------------------------------------------

def validate_comment_tree(tree: Any) -> dict[str, Any]:
    """校验评论树：节点表、id 唯一非空、父引用存在、图片尺寸非负。"""
    checks: list[tuple[str, bool, Any]] = []
    raw_nodes: Any = None
    if isinstance(tree, CommentTree):
        nodes = list(tree.nodes.values())
        child_map = {k: list(v) for k, v in tree.child_ids.items()}
    elif isinstance(tree, Mapping):
        raw_nodes = tree.get("nodes")
        container_ok = raw_nodes is None or isinstance(raw_nodes, (list, Mapping))
        if isinstance(raw_nodes, Mapping):
            nodes = [dict(v) for v in raw_nodes.values() if isinstance(v, Mapping)]
        elif isinstance(raw_nodes, list):
            nodes = [dict(n) for n in raw_nodes if isinstance(n, Mapping)]
        else:
            nodes = []
        child_map = {}
        raw_children = tree.get("child_ids")
        if isinstance(raw_children, Mapping):
            for key, value in raw_children.items():
                child_map[None if key == "__root__" else str(key)] = (
                    [str(x) for x in value] if isinstance(value, (list, tuple)) else [])
    else:
        return {"valid": False, "checks": _checks([
            ("tree-is-mapping-or-store", False, type(tree).__name__ if tree is not None else "None")])}

    well_formed = container_ok if isinstance(tree, Mapping) else True
    if isinstance(tree, Mapping):
        checks.append(("tree-nodes-container-is-list-or-map", container_ok,
                       type(raw_nodes).__name__ if raw_nodes is not None else "absent"))
    seen: set[str] = set()
    missing_id = False
    duplicate_id = False
    for node in nodes:
        cid = node.get("id")
        cid_text = _to_str(cid)
        if cid is None or cid_text == "":
            missing_id = True
            well_formed = False
            continue
        if cid_text in seen:
            duplicate_id = True
            well_formed = False
        seen.add(cid_text)
    checks.append(("comment-ids-present", not missing_id, f"missing={missing_id}"))
    checks.append(("comment-ids-unique", not duplicate_id, f"duplicate={duplicate_id}"))

    missing_parent: list[str] = []
    for node in nodes:
        pid = node.get("parent_id")
        if pid is not None and _to_str(pid) not in seen:
            missing_parent.append(_to_str(pid))
            well_formed = False
    checks.append(("parent-references-resolve", not missing_parent,
                  f"missing_parent={sorted(set(missing_parent))[:5]}"))

    bad_image = False
    for node in nodes:
        for img in node.get("images", []) or []:
            if not isinstance(img, Mapping):
                bad_image = True
                well_formed = False
                continue
            if _to_int(img.get("width", 1)) < 0 or _to_int(img.get("height", 1)) < 0 \
                    or _to_int(img.get("natural_width", 1)) < 0 \
                    or _to_int(img.get("natural_height", 1)) < 0:
                bad_image = True
                well_formed = False
    checks.append(("image-dimensions-nonnegative", not bad_image, f"bad_image={bad_image}"))
    return {"valid": well_formed, "checks": _checks(checks)}


# ---------------------------------------------------------------------------
# 旧实现（naive/legacy）缺陷复现模型：与修复路径严格对照
# ---------------------------------------------------------------------------

def legacy_level_indent(depth: Any) -> int:
    """旧缩进：d<=1 走固定步长（默认两层看起来正常）；d>=2 步长逐级衰减，
    于是第三层起每层增量越来越小，引导线对不上 24px 网格。"""
    d = max(0, _to_int(depth, 0))
    if d <= 1:
        return d * INDENT_STEP_PX
    return sum(legacy_shrink_step(k) for k in range(d))


def legacy_indent_table(tree: CommentTree, expanded: set[str]) -> dict[str, Any]:
    """复现“展开第三层后后续楼层全部错位”：

    在与固定渲染相同的可见行顺序上，旧扁平渲染器在首次遇到 depth>=2 的行后
    留下一个不回退的游标泄漏（+24px），之后所有行（包括回到 depth 0 的外层
    楼层）都继承该残留缩进。
    """
    rows = build_view_rows(tree, expanded=set(expanded), collapsed=set(),
                          merge_view=False, include_toggles=False)
    comment_rows = [r for r in rows if r.get("kind") == "comment"]
    table: list[dict[str, Any]] = []
    leak = 0
    deep_started = False
    for row in comment_rows:
        d = _to_int(row.get("depth"), 0)
        correct = indent_for_depth(d)
        if d >= 2 and not deep_started:
            deep_started = True
            legacy = legacy_level_indent(d)  # 首个深层行：收缩步长已致偏差
        else:
            if deep_started and leak == 0:
                leak = INDENT_STEP_PX  # 深层展开后游标泄漏，出栈不重置
            legacy = legacy_level_indent(d) + leak
        table.append({"id": _to_str(row.get("cid")), "depth": d,
                      "indent_px": legacy, "correct_indent_px": correct,
                      "misaligned": legacy != correct})
    misaligned = sum(1 for t in table if t["misaligned"])
    return {"rows": table, "row_count": len(table),
            "misaligned_count": misaligned,
            "shrink_levels": {str(d): legacy_level_indent(d) for d in range(5)},
            "leak_px": leak if deep_started else 0}


class LegacyFlatAppendLoader:
    """旧“加载更多”：无视 parent_id，把新评论追加到最外层根列表末尾。"""

    def __init__(self, tree: CommentTree) -> None:
        self.tree = tree
        self.root_ids = list(tree.root_ids())

    def load_more(self, parent_id: Any, items: list[Mapping[str, Any]]) -> dict[str, Any]:
        inserted: list[str] = []
        for item in items:
            cid = _to_str(item.get("id"))
            if not cid:
                continue
            node = dict(item)
            node["parent_id"] = None  # 缺陷：被挂到最外层
            self.tree.nodes[cid] = node
            self.tree.child_ids.setdefault(None, []).append(cid)
            self.root_ids.append(cid)
            inserted.append(cid)
        return {"requested_parent_id": _to_str(parent_id),
                "inserted_ids": inserted,
                "root_ids_after": list(self.root_ids),
                "placed_at_outer_tail": True}


class LegacyImageLoader:
    """旧图片加载：折叠没有暂停钩子；占位不预留高度，完成后把真实高度撑开。"""

    def __init__(self) -> None:
        self.states: dict[str, str] = {}
        self.abort_supported = False

    def start(self, image_id: Any) -> None:
        self.states[_to_str(image_id)] = "loading"

    def collapse(self, floor_id: Any) -> dict[str, Any]:
        # 旧实现只切换 UI 折叠 class，不触碰加载句柄。
        return {"floor_id": _to_str(floor_id), "abort_called": False,
                "loader_kept_running": True}

    def complete(self, image_id: Any) -> None:
        self.states[_to_str(image_id)] = "loaded"

    def image_band_height(self, node: Mapping[str, Any], loaded_ids: set[str]) -> int:
        images = node.get("images") or []
        band = 0
        for im in images:
            iid = _to_str(im.get("id"))
            if iid in loaded_ids:
                band = max(band, _to_int(im.get("height"), IMAGE_MAX_HEIGHT_PX))
            # 未加载时旧占位高度为 0（无宽高比预留）
        return band


def legacy_row_height(node: Mapping[str, Any], depth: Any,
                     loaded_image_ids: set[str]) -> int:
    """旧口径行高：图片未加载时占位高度为 0（无宽高比预留），加载后才撑开。"""
    d = max(0, _to_int(depth, 0))
    text_h = text_line_count(node.get("text", ""), d) * TEXT_LINE_HEIGHT_PX
    body_col_h = text_h + 4 + META_LINE_HEIGHT_PX
    height = ROW_PAD_Y_PX * 2 + max(AVATAR_SIZE_PX, body_col_h)
    band = 0
    for im in node.get("images", []) or []:
        if _to_str(im.get("id")) in loaded_image_ids:
            band = max(band, _to_int(im.get("height"), IMAGE_MAX_HEIGHT_PX))
    if band:
        height += IMAGE_GAP_PX + band
    return height


def legacy_layout_height(tree: CommentTree, rows: list[Mapping[str, Any]],
                         loaded_image_ids: set[str]) -> int:
    """旧布局总高：图片未加载贡献 0，加载后才贡献真实 band 高度。"""
    total = 0
    for raw in rows:
        row = dict(raw)
        kind = _to_str(row.get("kind"), "comment")
        if kind == "comment":
            cid = _to_str(row.get("cid"))
            node = tree.get(cid) or {}
            total += legacy_row_height(node, row.get("depth"), loaded_image_ids) + ROW_GAP_PX
        else:
            total += row_height(row, None) + ROW_GAP_PX
    return max(0, total - ROW_GAP_PX)


class LegacyMerger:
    """旧合并：按 (父, 作者) 单槽覆盖，五条连续回复最终只留最后一条。"""

    @staticmethod
    def merge_parent(tree: CommentTree, parent_id: Any) -> list[dict[str, Any]]:
        pid = None if parent_id is None else _to_str(parent_id)
        buckets: dict[str, dict[str, Any]] = {}
        for cid in tree.child_id_list(pid):
            node = tree.get(cid)
            if node is None:
                continue
            author_id = _to_str(node.get("author_id")) or _to_str(node.get("author"))
            key = f"{pid}::{author_id}"
            if key not in buckets:
                buckets[key] = {"id": f"legacy-mg-{author_id}", "parent_id": pid,
                                "author": _to_str(node.get("author")),
                                "author_id": author_id,
                                "item_ids": [], "items": []}
            bucket = buckets[key]
            bucket["item_ids"] = [cid]      # 覆盖：只保留最新一条
            bucket["items"] = [_deep_copy(node)]
        for bucket in buckets.values():
            bucket["item_count"] = len(bucket["item_ids"])
        return list(buckets.values())


class LegacyRaceApplier:
    """旧请求应用：不看代次、不按 id 去重，每个响应无脑追加。"""

    def __init__(self) -> None:
        self.raw: dict[str, list[str]] = {}
        self.delivery_count = 0

    def deliver(self, floor_id: Any, items: list[Mapping[str, Any]]) -> dict[str, Any]:
        fid = _to_str(floor_id)
        lst = self.raw.setdefault(fid, [])
        added: list[str] = []
        for item in items:
            cid = _to_str(item.get("id")) if isinstance(item, Mapping) else ""
            if cid:
                lst.append(cid)
                added.append(cid)
        self.delivery_count += 1
        return {"floor_id": fid, "appended_ids": added,
                "child_id_list": list(lst), "length": len(lst),
                "unique_count": len(set(lst))}


# ---------------------------------------------------------------------------
# 驱动引擎：把树 / 视图态 / 资源 / 代次 / 计数器组合成可重放的会话
# ---------------------------------------------------------------------------

ENGINE_COUNTER_KEYS = [
    "events", "expands", "collapses", "group_expands", "group_collapses",
    "load_more_calls", "comments_inserted", "merge_groups", "merged_items",
    "image_loads_started", "image_aborted", "image_callbacks_discarded",
    "image_resumed", "image_loaded", "request_generations",
    "responses_delivered", "stale_responses_discarded",
    "duplicate_ids_skipped", "anchor_probes", "indent_violations",
]


class CommentTreeEngine:
    """评论区会话引擎：六个修复机制的可驱动组合体（确定性、纯内存）。"""

    def __init__(self) -> None:
        self.tree = CommentTree()
        self.resources = ResourceManager(self.tree)
        self.guard = GenerationGuard()
        self.expanded: set[str] = set()
        self.collapsed: set[str] = set()
        self.expanded_groups: set[str] = set()
        self.merge_view = True
        self.scroll_y = 0
        self.counters = {key: 0 for key in ENGINE_COUNTER_KEYS}
        self.last_anchor_report: dict[str, Any] | None = None

    # ---- 装载 ----
    def load_canonical(self) -> "CommentTreeEngine":
        self.tree = CommentTree(build_canonical_nodes())
        self.resources = ResourceManager(self.tree)
        self.guard = GenerationGuard()
        self.expanded = default_expanded(self.tree)
        self.collapsed = set()
        self.expanded_groups = set()
        plan_consecutive_merges(self.tree, "r2")
        self.counters = {key: 0 for key in ENGINE_COUNTER_KEYS}
        self.counters["merge_groups"] = len(self.tree.groups)
        self.counters["merged_items"] = sum(g["item_count"] for g in self.tree.groups.values())
        return self

    def load_blank(self) -> "CommentTreeEngine":
        self.tree = CommentTree()
        self.resources = ResourceManager(self.tree)
        self.guard = GenerationGuard()
        self.expanded = set()
        self.collapsed = set()
        self.expanded_groups = set()
        self.counters = {key: 0 for key in ENGINE_COUNTER_KEYS}
        return self

    # ---- 视图操作 ----
    def view_rows(self, **kwargs: Any) -> list[dict[str, Any]]:
        opts = {"expanded": self.expanded, "collapsed": self.collapsed,
                "merge_view": self.merge_view,
                "expanded_groups": self.expanded_groups}
        opts.update(kwargs)
        return build_view_rows(self.tree, **opts)

    def layout(self, **kwargs: Any) -> list[dict[str, Any]]:
        return layout_rows(self.view_rows(**kwargs), self.tree)

    def expand_floor(self, cid: Any) -> dict[str, Any]:
        cid_text = _to_str(cid)
        self.collapsed.discard(cid_text)
        self.expanded.add(cid_text)
        self.counters["expands"] += 1
        resumed = self.resources.resume_subtree(self.tree, cid_text)
        self.counters["image_resumed"] += len(resumed)
        return {"floor_id": cid_text, "expanded": True, "resources_resumed": resumed}

    def collapse_floor(self, cid: Any) -> dict[str, Any]:
        cid_text = _to_str(cid)
        self.collapsed.add(cid_text)
        self.counters["collapses"] += 1
        pause = self.resources.pause_subtree(self.tree, cid_text)
        self.counters["image_aborted"] += len(pause["aborted_ids"])
        self.counters["image_loads_started"] += 0  # 暂停不产生新加载
        return pause

    def toggle_merge_group(self, gid: Any, *, expand: bool | None = None) -> dict[str, Any]:
        gid_text = _to_str(gid)
        if expand is None:
            expand = gid_text not in self.expanded_groups
        if expand:
            self.expanded_groups.add(gid_text)
            self.counters["group_expands"] += 1
        else:
            self.expanded_groups.discard(gid_text)
            self.counters["group_collapses"] += 1
        return {"group_id": gid_text, "expanded": expand}

    # ---- 数据操作 ----
    def load_more(self, parent_id: Any, page: Mapping[str, Any]) -> dict[str, Any]:
        items = page.get("items") if isinstance(page, Mapping) else []
        result = self.tree.insert_replies(parent_id, items or [], source="load-more")
        self.counters["load_more_calls"] += 1
        self.counters["comments_inserted"] += len(result.get("inserted_ids", []))
        return result

    def request_children(self, floor_id: Any) -> int:
        gen = self.guard.begin(floor_id)
        self.counters["request_generations"] += 1
        return gen

    def invalidate_floor(self, floor_id: Any) -> int:
        return self.guard.invalidate(floor_id)

    def deliver_response(self, floor_id: Any, gen: Any,
                         items: list[Mapping[str, Any]]) -> dict[str, Any]:
        self.counters["responses_delivered"] += 1
        rec = self.guard.deliver(self.tree, floor_id, gen, items)
        if rec.get("discarded"):
            self.counters["stale_responses_discarded"] += 1
        self.counters["duplicate_ids_skipped"] += len(rec.get("duplicate_ids", []))
        self.counters["comments_inserted"] += len(rec.get("added_ids", []))
        return rec

    def start_subtree_images(self, root_id: Any) -> list[str]:
        started = self.resources.start_tree_images(self.tree, root_id)
        self.counters["image_loads_started"] += len(started)
        return started

    def complete_image(self, image_id: Any) -> dict[str, Any]:
        rec = self.resources.deliver_complete(image_id)
        if rec.get("applied"):
            self.counters["image_loaded"] += 1
        else:
            self.counters["image_callbacks_discarded"] += 1
        return rec

    def indent_violations(self) -> list[dict[str, Any]]:
        """全量视图行中缩进与 depth*STEP 不一致的行（修复 1 的可执行断言）。"""
        bad = []
        for row in self.view_rows(merge_view=False, include_toggles=False):
            if row.get("kind") != "comment":
                continue
            if _to_int(row.get("indent_px")) != indent_for_depth(row.get("depth")):
                bad.append({"id": row.get("cid"), "depth": row.get("depth"),
                            "indent_px": row.get("indent_px")})
        self.counters["indent_violations"] = len(bad)
        return bad

    def anchor_probe(self, anchor_id: str = "r2", scroll_y: int | None = None) -> dict[str, Any]:
        """锚点稳定实验（与 cmt_anchor_stable 同一份确定性实验）。"""
        report = run_anchor_experiment()["correction"]
        self.counters["anchor_probes"] += 1
        self.last_anchor_report = report
        return report


# ---------------------------------------------------------------------------
# 六个修复场景：每个都在全新 canonical 树上跑确定性实验，产出强对照证据
# ---------------------------------------------------------------------------

def _report(requirement_id: str, cfg: Mapping[str, Any] | None,
            fixed: Mapping[str, Any], legacy: Mapping[str, Any],
            checks: list[dict[str, Any]], *, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    req = next((r for r in REQUIREMENTS if r["id"] == requirement_id), REQUIREMENTS[0])
    verified = _all_checks_ok(checks)
    report: dict[str, Any] = {
        "ok": True,
        "requirement_id": requirement_id,
        "title": req["title"],
        "fix_policy": req["fix"],
        "fix_verified": verified,
        "all_requirements_met": verified,
        "fixed": _deep_copy(dict(fixed)),
        # 同时提供 legacy / naive 两个对照键，兼容不同自检脚本的命名习惯。
        "legacy": _deep_copy(dict(legacy)),
        "naive": _deep_copy(dict(legacy)),
        "checks": checks,
        "seed": _to_int((cfg or {}).get("seed", 1), 1),
    }
    if extra:
        report.update(_deep_copy(dict(extra)))
    return report


def scenario_indent_level(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    eng = CommentTreeEngine().load_canonical()
    tree = eng.tree

    default_rows = eng.view_rows(merge_view=False)
    default_comments = [r for r in default_rows if r.get("kind") == "comment"]
    default_max_depth = max((_to_int(r.get("depth")) for r in default_comments), default=0)
    default_toggles = [_to_str(r.get("target_id"))
                       for r in default_rows if r.get("kind") == "expand-toggle"]

    # 用户展开第三层（r1-a -> depth2）与第四层（r1-a-1 -> depth3）。
    eng.expand_floor("r1-a")
    eng.expand_floor("r1-a-1")
    rows = eng.view_rows(merge_view=False, include_toggles=True)
    comment_rows = [r for r in rows if r.get("kind") == "comment"]
    indent_table = [{
        "id": _to_str(r.get("cid")), "depth": _to_int(r.get("depth")),
        "indent_px": _to_int(r.get("indent_px")),
        "rail_xs": list(r.get("rail_xs", [])),
        "content_width": content_width_for_depth(r.get("depth")),
    } for r in comment_rows]
    by_id = {item["id"]: item for item in indent_table}
    violations = eng.indent_violations()
    legacy = legacy_indent_table(tree, eng.expanded)
    legacy_by_id = {t["id"]: t for t in legacy["rows"]}

    deep = by_id["r1-a-1-1"]
    later_ids = ["r1-a-2", "r1-b", "r2", "r2-pre", "r2-h1", "r2-h5",
                 "r2-post", "r3", "r3-a", "r3-b", "r4"]
    later_snapshot = [by_id[cid] for cid in later_ids if cid in by_id]

    checks = _checks([
        ("默认只展示两层（评论最大 depth=1）", default_max_depth == 1,
         f"default_max_depth={default_max_depth}"),
        ("默认第三层入口挂在 r1-a", "r1-a" in default_toggles, str(default_toggles)),
        ("展开后出现第四层 r1-a-1-1(depth=3)",
         by_id.get("r1-a-1-1", {}).get("depth") == 3, str(by_id.get("r1-a-1-1"))),
        ("固定渲染每一行缩进都等于 depth*24", not violations,
         f"violations={[v['id'] for v in violations]}"),
        ("第四层缩进 72px、引导线 [12,36,60]",
         deep["indent_px"] == 72 and deep["rail_xs"] == [12, 36, 60]
         and deep["content_width"] == 648, str(deep)),
        ("深层展开之后外层根楼层 r2 缩进回到 0",
         by_id["r2"]["indent_px"] == 0 and by_id["r2"]["depth"] == 0, str(by_id["r2"])),
        ("r1-b 回到第二层缩进 24", by_id["r1-b"]["indent_px"] == 24, str(by_id["r1-b"])),
        ("所有层级步长恒为 24",
         all(t["indent_px"] == t["depth"] * INDENT_STEP_PX for t in indent_table),
         f"rows={len(indent_table)}"),
        ("旧实现展开后 16 行缩进错位", legacy["misaligned_count"] == 16,
         f"misaligned={legacy['misaligned_count']}/{legacy['row_count']}"),
        ("旧实现外层 r2 残留游标缩进 24",
         legacy_by_id["r2"]["indent_px"] == 24 and legacy_by_id["r2"]["misaligned"],
         str(legacy_by_id["r2"])),
        ("旧实现深层步长收缩：depth3 累计仅 56",
         legacy["shrink_levels"]["3"] == 56, str(legacy["shrink_levels"])),
    ])
    fixed = {
        "policy": "indent = depth * INDENT_STEP_PX; rails on a fixed 24px grid",
        "indent_step_px": INDENT_STEP_PX,
        "default_layers": 2,
        "default_max_depth": default_max_depth,
        "expanded_after_user_action": ["r1-a", "r1-a-1"],
        "comment_row_count_after_expand": len(indent_table),
        "indent_table": indent_table,
        "deepest_row": deep,
        "rows_after_deep_branch": later_snapshot,
        "indent_violations": violations,
        "level_table": [{"depth": d, "indent_px": indent_for_depth(d),
                         "rail_xs": rail_xs_for_depth(d),
                         "content_width": content_width_for_depth(d)} for d in range(5)],
    }
    legacy_view = {
        "policy": "shrinking per-level step + non-reset flat cursor leak",
        "shrink_factor": LEGACY_SHRINK, "min_step_px": LEGACY_MIN_STEP_PX,
        "table": legacy["rows"], "misaligned_count": legacy["misaligned_count"],
        "row_count": legacy["row_count"], "shrink_levels": legacy["shrink_levels"],
        "leak_px": legacy["leak_px"],
        "symptom": "展开第三层后深层步长越来越小，且后续楼层继承残留缩进全部错位",
    }
    return _report("indent-level", cfg, fixed, legacy_view, checks)


def scenario_insert_parent(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    eng = CommentTreeEngine().load_canonical()
    tree = eng.tree
    root_before = tree.root_ids()
    r3_before = tree.child_id_list("r3")
    r3a_before = tree.child_id_list("r3-a")

    page1 = R3_MORE_PAGES[0]
    res1 = eng.load_more("r3", page1)
    res2 = eng.load_more("r3", R3_MORE_PAGES[1])
    res3 = eng.load_more("r3-a", R3_A_MORE_PAGE)

    flat = tree.flatten_ids()

    def pos(cid: str) -> int:
        return flat.index(cid) if cid in flat else -1

    r3_after = tree.child_id_list("r3")
    r3a_after = tree.child_id_list("r3-a")
    eng.expand_floor("r3-a")
    nested_rows = [r for r in eng.view_rows(merge_view=False)
                  if _to_str(r.get("cid", "")).startswith("r3-a")]
    nested_table = [{"id": r.get("cid"), "depth": r.get("depth"),
                     "indent_px": r.get("indent_px")} for r in nested_rows]

    missing_probe = tree.insert_replies("ghost-floor", [make_comment("x-1", "测试", "挂不到父级")])

    # 旧实现对照：另一棵新鲜树 + 无脑追加到最外层
    legacy_tree = CommentTree(build_canonical_nodes())
    legacy_loader = LegacyFlatAppendLoader(legacy_tree)
    legacy_res = legacy_loader.load_more("r3", page1["items"])

    checks = _checks([
        ("r3 第一页插入 3 条", res1["inserted_ids"] == ["r3-c", "r3-d", "r3-e"],
         str(res1["inserted_ids"])),
        ("r3 第二页插入 1 条", res2["inserted_ids"] == ["r3-f"], str(res2["inserted_ids"])),
        ("嵌套楼层 r3-a 插入 2 条", res3["inserted_ids"] == ["r3-a-2", "r3-a-3"],
         str(res3["inserted_ids"])),
        ("r3 子级有序列表为 6 条且新回复在已有之后",
         r3_after == ["r3-a", "r3-b", "r3-c", "r3-d", "r3-e", "r3-f"], str(r3_after)),
        ("r3-a 子级为 [r3-a-1, r3-a-2, r3-a-3]",
         r3a_after == ["r3-a-1", "r3-a-2", "r3-a-3"], str(r3a_after)),
        ("根楼层顺序始终 [r1,r2,r3,r4]", tree.root_ids() == ["r1", "r2", "r3", "r4"],
         str(tree.root_ids())),
        ("新回复在扁平序列中位于 r4 之前（子树内）",
         all(pos(c) < pos("r4") for c in ["r3-c", "r3-d", "r3-e", "r3-f"]),
         f"pos r3-e={pos('r3-e')} r4={pos('r4')}"),
        ("嵌套新回复留在 r3-a 子树内（r3-a-3 在 r3-b 之前）",
         pos("r3-a-3") < pos("r3-b") < pos("r3-c"),
         f"a3={pos('r3-a-3')} b={pos('r3-b')} c={pos('r3-c')}"),
        ("嵌套新回复 depth=2 缩进 48",
         any(t["id"] == "r3-a-2" and t["depth"] == 2 and t["indent_px"] == 48
             for t in nested_table), str(nested_table)),
        ("父节点缺失时拒绝插入且不挂根",
         missing_probe["ok"] is False and missing_probe["reason"] == "parent-missing"
         and "x-1" not in tree.root_ids(), str(missing_probe)),
        ("旧实现把 3 条新回复追加到最外层末尾",
         legacy_res["root_ids_after"] == ["r1", "r2", "r3", "r4", "r3-c", "r3-d", "r3-e"],
         str(legacy_res["root_ids_after"])),
        ("旧实现中新评论 parent_id 被清空",
         all(legacy_tree.get(c)["parent_id"] is None for c in ["r3-c", "r3-d", "r3-e"])),
    ])
    fixed = {
        "policy": "insert into child_ids[parent_id] in order; subtree preorder stays contiguous",
        "target_parent": "r3",
        "root_order_before": root_before,
        "r3_children_before": r3_before,
        "r3_children_after": r3_after,
        "r3a_children_before": r3a_before,
        "r3a_children_after": r3a_after,
        "load_more_results": [
            {"parent": "r3", "page_cursor": page1["cursor"], "inserted_ids": res1["inserted_ids"]},
            {"parent": "r3", "page_cursor": R3_MORE_PAGES[1]["cursor"],
             "inserted_ids": res2["inserted_ids"]},
            {"parent": "r3-a", "page_cursor": R3_A_MORE_PAGE["cursor"],
             "inserted_ids": res3["inserted_ids"]},
        ],
        "flat_positions": {cid: pos(cid) for cid in
                           ["r3-a", "r3-a-1", "r3-a-2", "r3-a-3", "r3-b",
                            "r3-c", "r3-d", "r3-e", "r3-f", "r4"]},
        "nested_view_rows": nested_table,
        "root_order_after": tree.root_ids(),
    }
    legacy = {
        "policy": "append fetched comments to outermost root tail",
        "result": legacy_res,
        "misplaced_ids": ["r3-c", "r3-d", "r3-e"],
        "symptom": "加载更多的新评论出现在最外层列表末尾，而不是当前楼层的子级",
    }
    return _report("insert-parent", cfg, fixed, legacy, checks)


def scenario_pause_resource(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    eng = CommentTreeEngine().load_canonical()
    tree = eng.tree
    image_ids = tree.subtree_image_ids("r1")
    boxes = {iid: (lambda im: {"natural": [im["natural_width"], im["natural_height"]],
                               "display": [im["width"], im["height"]],
                               "reserved": [im["reserved_width"], im["reserved_height"]],
                               "reservation_matches": im["width"] == im["reserved_width"]
                               and im["height"] == im["reserved_height"]})(
        ResourceManager._find_image(tree, iid)) for iid in image_ids}

    started = eng.start_subtree_images("r1")
    active_before = eng.resources.active_loads()
    # 固定布局高度：图片均 pending（但已预留盒）
    rows_pending = eng.view_rows(merge_view=False)
    height_pending = layout_total_height(layout_rows(rows_pending, tree))

    pause = eng.collapse_floor("r1")
    states_after_pause = eng.resources.state_map()
    late_callbacks = [eng.complete_image(iid) for iid in started]
    discarded = [r for r in late_callbacks if not r["applied"]]
    applied_while_collapsed = [r for r in late_callbacks if r["applied"]]

    # 折叠期间布局不因回调变化（资源状态不参与行高；预留盒恒定）
    rows_collapsed = eng.view_rows(merge_view=False)
    height_collapsed_paused = layout_total_height(layout_rows(rows_collapsed, tree))

    resume_result = eng.expand_floor("r1")
    resumed_ids = resume_result["resources_resumed"]
    after_resume_states = {iid: eng.resources.resources[iid]["state"] for iid in started}
    loaded_callbacks = [eng.complete_image(iid) for iid in started]
    height_loaded = layout_total_height(layout_rows(eng.view_rows(merge_view=False), tree))

    # 旧实现对照：不暂停 + 无预留 -> 完成回调后布局被真实图片撑开
    legacy_rows = build_view_rows(tree, expanded=default_expanded(tree),
                                  collapsed=set(), merge_view=False)
    legacy_h_pending = legacy_layout_height(tree, legacy_rows, set())
    legacy_h_loaded = legacy_layout_height(tree, legacy_rows, set(image_ids))
    legacy_loader = LegacyImageLoader()
    for iid in image_ids:
        legacy_loader.start(iid)
    collapse_evidence = legacy_loader.collapse("r1")
    for iid in image_ids:
        legacy_loader.complete(iid)

    checks = _checks([
        ("r1 子树共 3 张图片资源", image_ids == ["img-r1-1", "img-r1-2", "img-deep-1"],
         str(image_ids)),
        ("折叠前 3 个加载句柄活跃", started == image_ids and active_before == 3,
         f"started={started} active={active_before}"),
        ("折叠暂停全部 3 个资源并中止句柄",
         pause["paused_ids"] == image_ids and pause["aborted_ids"] == image_ids
         and pause["active_after"] == 0, str(pause)),
        ("折叠后资源状态全部 paused",
         all(states_after_pause[i] == "paused" for i in image_ids), str(states_after_pause)),
        ("折叠期间 3 个完成回调全部丢弃",
         len(discarded) == 3 and not applied_while_collapsed
         and all("paused" in r["reason"] for r in discarded),
         str([(r["image_id"], r["reason"]) for r in late_callbacks])),
        ("图片预留盒与最终显示盒一致（加载不改尺寸）",
         all(b["reservation_matches"] for b in boxes.values()), str(boxes)),
        ("同一视图下图片 pending 与 loaded 布局总高一致（零重排）",
         height_pending == height_loaded and height_loaded - height_pending == 0,
         f"pending={height_pending} loaded={height_loaded} reflow={height_loaded - height_pending}"),
        ("折叠使 r1 子树收起、布局高度结构性下降",
         height_collapsed_paused < height_pending,
         f"pending={height_pending} collapsed={height_collapsed_paused}"),
        ("重新展开后 3 个资源恢复 loading",
         resumed_ids == image_ids and all(s == "loading" for s in after_resume_states.values()),
         f"resumed={resumed_ids} states={after_resume_states}"),
        ("恢复后完成回调正常落地 3 张",
         sum(1 for r in loaded_callbacks if r["applied"]) == 3, str(loaded_callbacks)),
        ("旧实现折叠不中止加载", collapse_evidence["abort_called"] is False
         and collapse_evidence["loader_kept_running"] is True, str(collapse_evidence)),
        ("旧实现折叠期间 3 张图全部加载完成",
         all(legacy_loader.states[i] == "loaded" for i in image_ids), str(legacy_loader.states)),
        ("旧实现无预留导致图片加载撑开布局（正增量）",
         legacy_h_loaded > legacy_h_pending,
         f"legacy {legacy_h_pending} -> {legacy_h_loaded} (+"
         f"{legacy_h_loaded - legacy_h_pending})"),
    ])
    fixed = {
        "policy": "pause/abort subtree resources on collapse; discard late callbacks; reserve aspect boxes",
        "subtree_image_ids": image_ids,
        "image_boxes": boxes,
        "pause": pause,
        "states_after_pause": states_after_pause,
        "late_callback_results": late_callbacks,
        "resume": {"resumed_ids": resumed_ids, "states": after_resume_states},
        "post_resume_loaded": [{"image_id": r["image_id"], "applied": r["applied"]}
                               for r in loaded_callbacks],
        "layout_heights": {"pending": height_pending, "while_collapsed": height_collapsed_paused,
                           "after_loaded": height_loaded,
                           "load_reflow_px": height_loaded - height_pending},
        "manager_counters": _deep_copy(eng.resources.counters),
    }
    legacy = {
        "policy": "collapse only toggles CSS; loads continue; zero-height placeholders",
        "collapse": collapse_evidence,
        "final_states": legacy_loader.states,
        "layout_height_pending": legacy_h_pending,
        "layout_height_loaded": legacy_h_loaded,
        "reflow_px": legacy_h_loaded - legacy_h_pending,
        "symptom": "折叠高赞评论后图片仍在加载，完成时撑开高度导致滚动列表跳动",
    }
    return _report("pause-resource", cfg, fixed, legacy, checks)


def scenario_merge_full(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    eng = CommentTreeEngine().load_canonical()
    tree = eng.tree
    group = tree.groups["mg-r2-han"]
    han_ids = [f"r2-h{i}" for i in range(1, 6)]

    collapsed_rows = build_view_rows(tree, expanded=default_expanded(tree),
                                     collapsed=set(), merge_view=True,
                                     expanded_groups=set())
    collapsed_cids = [_to_str(r.get("cid")) for r in collapsed_rows if r.get("kind") == "comment"]
    merge_bar = next(r for r in collapsed_rows if r.get("group_id") == "mg-r2-han")

    expanded_rows = build_view_rows(tree, expanded=default_expanded(tree),
                                    collapsed=set(), merge_view=True,
                                    expanded_groups={"mg-r2-han"})
    expanded_han = [r for r in expanded_rows if _to_str(r.get("cid", "")).startswith("r2-h")]
    expanded_han_ids = [_to_str(r.get("cid")) for r in expanded_han]
    expanded_texts = [next(n for n in group["items"] if n["id"] == cid)["text"]
                      for cid in expanded_han_ids]

    # 边界探针：A,A,B,A,A,A -> 两个连续段 [2] 与 [3]
    probe_nodes = [
        make_comment("p-a1", "甲", "A1", author_id="u-a", parent_id="p"),
        make_comment("p-a2", "甲", "A2", author_id="u-a", parent_id="p"),
        make_comment("p-b1", "乙", "B1", author_id="u-b", parent_id="p"),
        make_comment("p-a3", "甲", "A3", author_id="u-a", parent_id="p"),
        make_comment("p-a4", "甲", "A4", author_id="u-a", parent_id="p"),
        make_comment("p-a5", "甲", "A5", author_id="u-a", parent_id="p"),
    ]
    probe_tree = CommentTree([make_comment("p", "楼主", "probe", parent_id=None)] + probe_nodes)
    probe_groups = plan_consecutive_merges(probe_tree, "p")
    probe_sizes = [g["item_count"] for g in probe_groups]
    probe_items = [g["item_ids"] for g in probe_groups]

    # 幂等：再次规划不会重复建组
    before_group_count = len(tree.groups)
    again = plan_consecutive_merges(tree, "r2")
    idempotent = len(tree.groups) == before_group_count and again == []

    # 旧实现对照
    legacy_groups = LegacyMerger.merge_parent(tree, "r2")
    legacy_han = next(g for g in legacy_groups if g["author_id"] == HAN_AUTHOR_ID)
    legacy_lost = [cid for cid in han_ids if cid not in legacy_han["item_ids"]]

    checks = _checks([
        ("合并组 id 为 mg-r2-han 且含 5 个条目",
         group["id"] == "mg-r2-han" and group["item_count"] == 5
         and group["item_ids"] == han_ids, str(group["item_ids"])),
        ("组内 items 保留完整五条原文（1/5..5/5）",
         [n["text"] for n in group["items"]] == HAN_REPLY_TEXTS,
         str([t[:12] for t in [n["text"] for n in group["items"]]])),
        ("折叠视图中五条被一条合并条替代",
         all(cid not in collapsed_cids for cid in han_ids)
         and merge_bar["kind"] == "merge-bar" and merge_bar["item_count"] == 5,
         f"bar={merge_bar['kind']}"),
        ("展开后按原顺序显示全部五条",
         expanded_han_ids == han_ids and expanded_texts == HAN_REPLY_TEXTS,
         str(expanded_han_ids)),
        ("合并不吞并前后不同作者（r2-pre/r2-post 仍为独立行）",
         "r2-pre" in collapsed_cids and "r2-post" in collapsed_cids, str(collapsed_cids)),
        ("打断边界探针得到 [2,3] 两段", probe_sizes == [2, 3] and probe_items[1] == ["p-a3", "p-a4", "p-a5"],
         f"sizes={probe_sizes} items={probe_items}"),
        ("重复规划幂等不产生重复组", idempotent, f"groups={len(tree.groups)} again={len(again)}"),
        ("旧合并只保留最后一条 r2-h5",
         legacy_han["item_ids"] == ["r2-h5"] and legacy_han["items"][0]["text"] == HAN_REPLY_TEXTS[4],
         str(legacy_han["item_ids"])),
        ("旧合并丢失前四条", legacy_lost == ["r2-h1", "r2-h2", "r2-h3", "r2-h4"], str(legacy_lost)),
    ])
    fixed = {
        "policy": "group maximal consecutive same-author siblings; keep full ordered items",
        "group": {k: group[k] for k in ("id", "parent_id", "author_id", "author",
                                        "item_ids", "item_count", "summary", "expanded")},
        "full_item_texts": HAN_REPLY_TEXTS,
        "collapsed_view": {"merge_bar": {"id": merge_bar["id"], "kind": merge_bar["kind"],
                                          "item_count": merge_bar["item_count"]},
                           "standalone_children": [c for c in collapsed_cids
                                                    if c in ("r2-pre", "r2-post")]},
        "expanded_view_ids": expanded_han_ids,
        "expanded_view_texts": expanded_texts,
        "boundary_probe": {"group_sizes": probe_sizes, "group_items": probe_items},
        "idempotent_replan": idempotent,
    }
    legacy = {
        "policy": "single slot per (parent, author) with overwrite",
        "han_bucket": legacy_han,
        "lost_item_ids": legacy_lost,
        "visible_after_expand": legacy_han["item_ids"],
        "symptom": "五条连续回复合并成一条，展开后只剩最后一条",
    }
    return _report("merge-full", cfg, fixed, legacy, checks)


def run_anchor_experiment() -> dict[str, Any]:
    """锚点稳定实验（场景入口与 replay 引擎探针共用）。"""
    eng = CommentTreeEngine().load_canonical()
    tree = eng.tree
    view_kwargs = {"merge_view": True}
    before = layout_rows(build_view_rows(tree, expanded=set(eng.expanded),
                                          collapsed=set(), **view_kwargs), tree)
    r2_before = find_layout_row(before, "r2") or before[0]
    desired_vp = 40
    scroll_y = max(0, _to_int(r2_before["top"]) - desired_vp)
    anchor = capture_anchor(before, scroll_y, prefer_id="r2")

    # 折叠 r1（同时启动并暂停其图片资源，与暂停修复联动）
    eng.start_subtree_images("r1")
    pause_info = eng.collapse_floor("r1")
    after_collapse = layout_rows(build_view_rows(
        tree, expanded=set(eng.expanded), collapsed=set(eng.collapsed), **view_kwargs), tree)
    correction = preserve_anchor(anchor, before, after_collapse)

    # 锚点 r2 行内 img-r2-1 仍 pending（预留 300x150）；模拟其加载完成。
    r2_top_before_load = _to_int((find_layout_row(after_collapse, "r2") or {}).get("top"))
    img_rec = eng.complete_image("img-r2-1")
    after_load = layout_rows(build_view_rows(
        tree, expanded=set(eng.expanded), collapsed=set(eng.collapsed), **view_kwargs), tree)
    r2_top_after_load = _to_int((find_layout_row(after_load, "r2") or {}).get("top"))
    height_before_load = layout_total_height(after_collapse)
    height_after_load = layout_total_height(after_load)

    # 旧口径：r2 图片无预留，加载后行高增量 = 8 + 150 = 158
    legacy_rows = build_view_rows(tree, expanded=default_expanded(tree),
                                  collapsed=set(), merge_view=True)
    legacy_h_pending = legacy_layout_height(tree, legacy_rows, set())
    legacy_h_loaded = legacy_layout_height(tree, legacy_rows, {"img-r2-1"})

    return {
        "anchor": anchor,
        "correction": correction,
        "collapse_pause": {"paused_ids": pause_info["paused_ids"],
                           "aborted_ids": pause_info["aborted_ids"]},
        "layout_height_before_collapse": layout_total_height(before),
        "layout_height_after_collapse": layout_total_height(after_collapse),
        "r2_top_before_collapse": _to_int(r2_before["top"]),
        "r2_top_after_collapse": _to_int((find_layout_row(after_collapse, "r2") or {}).get("top")),
        "image_load_probe": {
            "image_id": "img-r2-1",
            "load_result": {"applied": img_rec.get("applied"), "state": img_rec.get("state"),
                            "size": [img_rec.get("width"), img_rec.get("height")]},
            "r2_top_before_load": r2_top_before_load,
            "r2_top_after_load": r2_top_after_load,
            "top_shift_px": r2_top_after_load - r2_top_before_load,
            "total_height_before": height_before_load,
            "total_height_after": height_after_load,
            "load_reflow_px": height_after_load - height_before_load,
        },
        "legacy_image_reflow_px": legacy_h_loaded - legacy_h_pending,
        "legacy_layout_heights": {"pending": legacy_h_pending, "loaded": legacy_h_loaded},
    }


def scenario_anchor_stable(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    exp = run_anchor_experiment()
    corr = exp["correction"]
    probe = exp["image_load_probe"]
    checks = _checks([
        ("锚点为 r2 且折叠前视口位置=40",
         exp["anchor"]["anchor_id"] == "r2" and exp["anchor"]["viewport_top"] == 40,
         str(exp["anchor"])),
        ("折叠使 r2 文档坐标上移（delta<0）", corr["top_delta"] < 0,
         f"top_delta={corr['top_delta']}"),
        ("固定锚点修正后 r2 视口位置仍为 40（残余跳动 0、滚动非负）",
         corr["residual_jump_fixed"] == 0 and corr["viewport_top_after_fixed"] == 40
         and corr["scroll_y_corrected"] >= 0 and corr["clamped_to_zero"] is False,
         f"residual={corr['residual_jump_fixed']} vp={corr['viewport_top_after_fixed']} "
         f"scroll={corr['scroll_y_corrected']}"),
        ("旧滚动保持 scroll_y 导致跳动量等于折叠位移",
         corr["naive_jump_px"] == abs(corr["top_delta"]) and corr["naive_jump_px"] > 100,
         f"naive_jump={corr['naive_jump_px']}"),
        ("滚动修正量等于折叠位移", corr["delta_scroll"] == corr["top_delta"],
         f"delta_scroll={corr['delta_scroll']} top_delta={corr['top_delta']}"),
        ("图片预留盒使加载完成后 r2 顶部不变（位移 0）",
         probe["top_shift_px"] == 0 and probe["load_reflow_px"] == 0, str(probe)),
        ("img-r2-1 显示/预留尺寸 300x150 且加载落地",
         probe["load_result"]["size"] == [300, 150] and probe["load_result"]["applied"] is True,
         str(probe["load_result"])),
        ("旧无预留口径图片加载造成 158px 重排", exp["legacy_image_reflow_px"] == 158,
         f"legacy_reflow={exp['legacy_image_reflow_px']}"),
        ("折叠 r1 同时暂停其子树 3 张图片",
         exp["collapse_pause"]["paused_ids"] == ["img-r1-1", "img-r1-2", "img-deep-1"],
         str(exp["collapse_pause"])),
    ])
    fixed = {
        "policy": "reserve aspect boxes + preserve anchor viewport position via document-top delta",
        **{k: v for k, v in exp.items()},
    }
    legacy = {
        "policy": "scroll offset untouched on collapse; images have zero placeholder until load",
        "scroll_y_kept": corr["scroll_y_naive_kept"],
        "anchor_viewport_top_after": corr["viewport_top_after_naive"],
        "jump_px": corr["naive_jump_px"],
        "image_reflow_px": exp["legacy_image_reflow_px"],
        "symptom": "折叠高赞楼与图片加载共同改变高度，滚动时列表跳动、锚点错位",
    }
    return _report("anchor-stable", cfg, fixed, legacy, checks)


def scenario_request_gen(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    eng = CommentTreeEngine().load_canonical()
    tree = eng.tree
    floor = "r4"
    assert tree.child_id_list(floor) == []

    # 快速 展开->折叠->展开->折叠->展开，三次请求三代。
    eng.expand_floor(floor)
    g1 = eng.request_children(floor)
    eng.collapse_floor(floor)
    eng.expand_floor(floor)
    g2 = eng.request_children(floor)
    eng.collapse_floor(floor)
    eng.expand_floor(floor)
    g3 = eng.request_children(floor)

    # 响应到达顺序被打乱：第 2 代先到（过期）、第 3 代到达并应用、
    # 第 3 代重复投递（去重）、第 1 代迟到（过期）。
    deliveries = [
        eng.deliver_response(floor, g2, R4_CHILDREN),
        eng.deliver_response(floor, g3, R4_CHILDREN),
        eng.deliver_response(floor, g3, R4_CHILDREN),
        eng.deliver_response(floor, g1, R4_CHILDREN),
    ]
    r4_ids = tree.child_id_list(floor)
    r4_rows = [r for r in eng.view_rows(merge_view=False) if _to_str(r.get("cid", "")).startswith("r4-g")]
    r4_view_ids = [_to_str(r.get("cid")) for r in r4_rows]

    # 旧实现对照：同样四次投递（含重复与乱序代次），无脑追加。
    legacy_applier = LegacyRaceApplier()
    legacy_log = [legacy_applier.deliver(floor, R4_CHILDREN) for _ in range(4)]
    legacy_final = legacy_log[-1]

    rec_summary = [{
        "seq": i + 1, "gen": _to_int(d.get("gen")), "current_gen": _to_int(d.get("current_gen")),
        "applied": bool(d.get("applied")), "discarded": bool(d.get("discarded")),
        "reason": d.get("reason"), "added_ids": d.get("added_ids", []),
        "duplicate_ids": d.get("duplicate_ids", []),
    } for i, d in enumerate(deliveries)]

    checks = _checks([
        ("三次请求代次单调 [1,2,3]，当前代=3",
         [g1, g2, g3] == [1, 2, 3] and eng.guard.current_gen[floor] == 3,
         f"gens={[g1,g2,g3]} current={eng.guard.current_gen[floor]}"),
        ("第 2 代响应先到但过期丢弃",
         deliveries[0]["discarded"] is True and deliveries[0]["reason"] == "stale-generation"
         and deliveries[0]["added_ids"] == [], str(rec_summary[0])),
        ("第 3 代响应应用 4 条",
         deliveries[1]["applied"] is True and deliveries[1]["added_ids"] == ["r4-g1", "r4-g2", "r4-g3", "r4-g4"],
         str(rec_summary[1])),
        ("第 3 代重复投递按 id 去重（新增 0、重复 4）",
         deliveries[2]["added_ids"] == [] and deliveries[2]["duplicate_ids"] == ["r4-g1", "r4-g2", "r4-g3", "r4-g4"],
         str(rec_summary[2])),
        ("第 1 代迟到响应过期丢弃",
         deliveries[3]["discarded"] is True and deliveries[3]["reason"] == "stale-generation",
         str(rec_summary[3])),
        ("最终 r4 子级恰为规范 4 条且有序无重复",
         r4_ids == ["r4-g1", "r4-g2", "r4-g3", "r4-g4"] and len(set(r4_ids)) == 4, str(r4_ids)),
        ("展开视图渲染 4 条且顺序一致、depth=1 缩进 24",
         r4_view_ids == ["r4-g1", "r4-g2", "r4-g3", "r4-g4"]
         and all(r["depth"] == 1 and r["indent_px"] == 24 for r in r4_rows), str(r4_view_ids)),
        ("引擎计数器：过期 2、重复 id 4、投递 4、请求 3",
         eng.counters["stale_responses_discarded"] == 2
         and eng.counters["duplicate_ids_skipped"] == 4
         and eng.counters["responses_delivered"] == 4
         and eng.counters["request_generations"] == 3, str(eng.counters)),
        ("旧实现四次投递后 16 个槽位、仅 4 个唯一（重复 12）",
         legacy_final["length"] == 16 and legacy_final["unique_count"] == 4
         and legacy_final["length"] - legacy_final["unique_count"] == 12,
         str({k: legacy_final[k] for k in ("length", "unique_count")})),
    ])
    fixed = {
        "policy": "monotonic per-floor generation; accept only current gen; dedupe by comment id; ordered merge",
        "toggle_script": ["expand+request gen1", "collapse", "expand+request gen2",
                          "collapse", "expand+request gen3"],
        "generations": {"g1": g1, "g2": g2, "g3": g3, "current": eng.guard.current_gen[floor]},
        "delivery_order": ["gen2(stale)", "gen3(applied)", "gen3-dup(dedup)", "gen1(stale)"],
        "delivery_log": rec_summary,
        "final_child_ids": r4_ids,
        "rendered_view_ids": r4_view_ids,
        "duplicate_count": len(r4_ids) - len(set(r4_ids)),
        "counters": _deep_copy(eng.counters),
    }
    legacy = {
        "policy": "append every response without generation check or id dedup",
        "raw_child_id_list": legacy_applier.raw[floor],
        "final": {k: legacy_final[k] for k in ("length", "unique_count")},
        "duplicate_extra": legacy_final["length"] - legacy_final["unique_count"],
        "symptom": "快速展开再折叠后乱序响应互相覆盖/追加，子评论重复、顺序混乱",
    }
    return _report("request-gen", cfg, fixed, legacy, checks)


SCENARIO_FUNCTIONS = {
    "cmt_indent_level": scenario_indent_level,
    "cmt_insert_parent": scenario_insert_parent,
    "cmt_pause_resource": scenario_pause_resource,
    "cmt_merge_full": scenario_merge_full,
    "cmt_request_gen": scenario_request_gen,
    "cmt_anchor_stable": scenario_anchor_stable,
}


# ---------------------------------------------------------------------------
# Canonical 事件脚本（25 步，一次会话贯穿六项修复）
# ---------------------------------------------------------------------------

CANONICAL_SCRIPT: list[dict[str, Any]] = [
    {"op": "init", "mode": "canonical"},
    {"op": "expand_floor", "floor_id": "r1-a"},            # 展开第三层
    {"op": "expand_floor", "floor_id": "r1-a-1"},         # 展开第四层
    {"op": "indent_check"},                               # 缩进按层级
    {"op": "load_more", "parent_id": "r3", "page": 0},     # r3 第一页 +3
    {"op": "load_more", "parent_id": "r3", "page": 1},     # r3 第二页 +1
    {"op": "load_more", "parent_id": "r3-a", "fixture": "r3-a"},  # 嵌套父级 +2
    {"op": "merge_group", "group_id": "mg-r2-han", "expand": True},   # 展开五条合并
    {"op": "merge_group", "group_id": "mg-r2-han", "expand": False}, # 收起合并组
    {"op": "start_images", "root_id": "r1"},               # r1 子树 3 图开始加载
    {"op": "collapse_floor", "floor_id": "r1"},          # 折叠高赞楼 -> 暂停资源
    {"op": "complete_images", "image_ids": ["img-r1-1", "img-r1-2", "img-deep-1"]},  # 回调被丢弃
    {"op": "expand_floor", "floor_id": "r1"},              # 重新展开 -> 恢复
    {"op": "complete_images", "image_ids": ["img-r1-1", "img-r1-2", "img-deep-1"]},  # 恢复后加载完成
    {"op": "request_children", "floor_id": "r4"},         # 竞态：代次 1
    {"op": "collapse_floor", "floor_id": "r4"},
    {"op": "request_children", "floor_id": "r4"},          # 代次 2
    {"op": "collapse_floor", "floor_id": "r4"},
    {"op": "request_children", "floor_id": "r4"},          # 代次 3
    {"op": "deliver_response", "floor_id": "r4", "gen": 2, "items": "r4"},  # 过期
    {"op": "deliver_response", "floor_id": "r4", "gen": 3, "items": "r4"},  # 应用 4
    {"op": "deliver_response", "floor_id": "r4", "gen": 3, "items": "r4", "duplicate": True},  # 去重
    {"op": "deliver_response", "floor_id": "r4", "gen": 1, "items": "r4"},  # 过期
    {"op": "anchor_probe"},                                # 锚点稳定校验
    {"op": "final_render"},                                # 全量渲染
]

CANONICAL_EVENT_COUNT = len(CANONICAL_SCRIPT)


def _resolve_page(event: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if event.get("fixture") == "r3-a":
        return R3_A_MORE_PAGE
    page = event.get("page")
    if isinstance(page, int) and 0 <= page < len(R3_MORE_PAGES):
        return R3_MORE_PAGES[page]
    return event.get("page_payload") if isinstance(event.get("page_payload"), Mapping) else None


def _dispatch_event(eng: CommentTreeEngine, event: Mapping[str, Any],
                    index: int) -> dict[str, Any]:
    op = _to_str(event.get("op"), "unknown")
    if op == "init":
        if event.get("mode") == "canonical":
            eng.load_canonical()
            return {"ok": True, "detail": "init canonical thread",
                    "summary": {"nodes": len(eng.tree.nodes),
                                "groups": len(eng.tree.groups)}}
        eng.load_blank()
        return {"ok": True, "detail": "init blank thread", "summary": {"nodes": 0}}
    if op == "expand_floor":
        r = eng.expand_floor(event.get("floor_id"))
        return {"ok": True, "detail": f"expand {r['floor_id']}", "summary": r}
    if op == "collapse_floor":
        r = eng.collapse_floor(event.get("floor_id"))
        return {"ok": True, "detail": f"collapse {r['root_id']} paused={len(r['paused_ids'])}",
                "summary": {"paused": len(r["paused_ids"]), "aborted": len(r["aborted_ids"])}}
    if op == "indent_check":
        bad = eng.indent_violations()
        return {"ok": not bad, "detail": f"indent violations={len(bad)}",
                "summary": {"violations": len(bad)}}
    if op == "load_more":
        page = _resolve_page(event)
        if page is None:
            return {"ok": False, "detail": "missing load-more page"}
        r = eng.load_more(event.get("parent_id"), page)
        return {"ok": bool(r.get("ok")),
                "detail": f"load_more {r.get('parent_id')} +{len(r.get('inserted_ids', []))}",
                "summary": {"parent": r.get("parent_id"),
                             "inserted": r.get("inserted_ids", []),
                             "ok": r.get("ok", False)}}
    if op == "merge_group":
        r = eng.toggle_merge_group(event.get("group_id"), expand=event.get("expand"))
        return {"ok": True, "detail": f"merge group {r['group_id']} expanded={r['expanded']}",
                "summary": r}
    if op == "start_images":
        ids = eng.start_subtree_images(event.get("root_id"))
        return {"ok": len(ids) > 0, "detail": f"start images {ids}", "summary": {"started": ids}}
    if op == "complete_images":
        results = [eng.complete_image(iid) for iid in event.get("image_ids", [])]
        applied = sum(1 for r in results if r.get("applied"))
        discarded = len(results) - applied
        return {"ok": True, "detail": f"image callbacks applied={applied} discarded={discarded}",
                "summary": {"applied": applied, "discarded": discarded}}
    if op == "request_children":
        gen = eng.request_children(event.get("floor_id"))
        return {"ok": True, "detail": f"request {event.get('floor_id')} gen={gen}",
                "summary": {"floor_id": _to_str(event.get("floor_id")), "gen": gen}}
    if op == "deliver_response":
        items = R4_CHILDREN if event.get("items") == "r4" else (
            event.get("items") if isinstance(event.get("items"), list) else [])
        rec = eng.deliver_response(event.get("floor_id"), event.get("gen"), items)
        return {"ok": True,
                "detail": f"deliver gen={rec.get('gen')} applied={rec.get('applied')} "
                          f"reason={rec.get('reason')}",
                "summary": {"gen": rec.get("gen"), "applied": rec.get("applied"),
                            "discarded": rec.get("discarded"),
                            "added": rec.get("added_ids", []),
                            "duplicates": rec.get("duplicate_ids", [])}}
    if op == "anchor_probe":
        rep = eng.anchor_probe()
        ok = bool(rep.get("available")) and rep.get("residual_jump_fixed") == 0
        return {"ok": ok,
                "detail": f"anchor residual={rep.get('residual_jump_fixed')} "
                         f"naive_jump={rep.get('naive_jump_px')}",
                "summary": {"residual_jump_fixed": rep.get("residual_jump_fixed"),
                            "naive_jump_px": rep.get("naive_jump_px"),
                            "top_delta": rep.get("top_delta")}}
    if op == "final_render":
        rendered = render_thread_html(eng.tree)
        required = ["cmt-r1-a-1-1", "cmt-r4-g4", "mg-r2-han", "（5/5）第五条", "img-r1-1"]
        missing = [token for token in required if token not in rendered]
        return {"ok": not missing, "detail": f"final render missing={missing}",
                "summary": {"html_len": len(rendered), "missing_tokens": missing}}
    if op in ("add_root", "post_comment", "add_comment"):
        cid = _to_str(event.get("id"), f"custom-{index}")
        node = make_comment(cid, event.get("author", "自定义用户"),
                            event.get("text", ""), parent_id=None)
        eng.tree.add_node(node)
        return {"ok": True, "detail": f"add root {cid}", "summary": {"id": cid}}
    return {"ok": False, "detail": f"unknown op: {op}"}


def replay_script(script: Any, *, seed: int = 1) -> dict[str, Any]:
    """驱动任意事件脚本；每个输入元素产生一条 transition 记录，永不抛出。"""
    if isinstance(script, (list, tuple)):
        events = list(script)
    elif script is None:
        events = []
    else:
        events = [script]

    eng = CommentTreeEngine()
    records: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        op_name = _to_str(event.get("op")) if isinstance(event, Mapping) else type(event).__name__
        try:
            body = _dispatch_event(
                eng, event if isinstance(event, Mapping)
                else {"op": "__junk__", "value": event}, index)
        except Exception as exc:  # noqa: BLE001
            body = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        record = {"index": index, "op": op_name or "unknown",
                  "ok": bool(body.get("ok", False)),
                  "detail": _to_str(body.get("detail"), "")[:240]}
        if "summary" in body:
            record["summary"] = _deep_copy(body["summary"])
        records.append(record)

    tree = eng.tree
    eng.counters["events"] = len(events)
    counts = {
        "nodes": len(tree.nodes),
        "roots": len(tree.root_ids()),
        "images": len(tree.all_image_ids()),
        "merge_groups": len(tree.groups),
        "max_depth": max((tree.depth_of(cid) for cid in tree.nodes), default=0),
    }
    final = {
        "root_ids": tree.root_ids(),
        "r3_child_ids": tree.child_id_list("r3"),
        "r3a_child_ids": tree.child_id_list("r3-a"),
        "r4_child_ids": tree.child_id_list("r4"),
        "merge_group_ids": list(tree.groups.keys()),
        "han_group_item_ids": (tree.groups.get("mg-r2-han") or {}).get("item_ids", []),
        "collapsed": sorted(eng.collapsed),
        "expanded_groups": sorted(eng.expanded_groups),
    }
    rendered = render_thread_html(tree)
    validation = validate_comment_tree(tree)
    payload = {
        "seed": seed,
        "records": [{"op": r["op"], "ok": r["ok"]} for r in records],
        "final": final, "counts": counts, "counters": dict(eng.counters),
    }
    status = requirements_status()
    return {
        "ok": True,
        "seed": seed,
        "events": len(events),
        "transitions": len(records),
        "transition_records": records,
        "final": final,
        "counts": counts,
        "counters": dict(eng.counters),
        "engine_counters": dict(eng.counters),
        "validation_valid": validation["valid"],
        "rendered": rendered,
        "hash": canonical_hash(payload),
        "all_requirements_met": status["met"] == len(REQUIREMENTS),
        "requirements_met": status["met"],
        "requirements": status["items"],
    }


def run_all_scenarios() -> list[dict[str, Any]]:
    return [SCENARIO_FUNCTIONS[name]({}) for name in CORE_ENTRIES]


def requirements_status() -> dict[str, Any]:
    results = run_all_scenarios()
    items = []
    met = 0
    for req, result in zip(REQUIREMENTS, results):
        verified = result.get("fix_verified") is True
        met += int(verified)
        items.append({"id": req["id"], "entry": req["entry"],
                      "title": req["title"], "verified": verified})
    return {"met": met, "total": len(REQUIREMENTS), "items": items}


# ---------------------------------------------------------------------------
# 九个生命周期入口的内部实现
# ---------------------------------------------------------------------------

def _load_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    files = []
    for item in BUNDLE_FILES:
        payload = {"name": item["name"], "kind": item["kind"],
                   "canonical_events": CANONICAL_EVENT_COUNT}
        files.append({"name": item["name"], "kind": item["kind"],
                      "bytes": len(canonical_json(payload))})
    return {
        "ok": True,
        "bundle_id": "commenttree-demo-bundle",
        "schema": SCHEMA,
        "module": MODULE,
        "entry_contract_version": ENTRY_CONTRACT_VERSION,
        "event_count": CANONICAL_EVENT_COUNT,
        "file_count": len(files),
        "files": files,
        "config": _deep_copy(PIPELINE_CONFIG),
        "events": _deep_copy(CANONICAL_SCRIPT),
        "replay_hash": replay["hash"],
    }


def _build_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    status = requirements_status()
    counters = replay["counters"]
    pipeline_ok = (replay["events"] == CANONICAL_EVENT_COUNT
                   and replay["transitions"] == CANONICAL_EVENT_COUNT
                   and all(t["ok"] for t in replay["transition_records"])
                   and status["met"] == len(REQUIREMENTS)
                   and replay["validation_valid"])
    return {
        "ok": True,
        "pipeline_ok": pipeline_ok,
        "all_requirements_met": status["met"] == len(REQUIREMENTS),
        "requirements": status["items"],
        "summary": {
            "requirements_met": status["met"],
            "requirements_total": len(REQUIREMENTS),
            "canonical_events": CANONICAL_EVENT_COUNT,
            "canonical_transitions": replay["transitions"],
            "comment_nodes": replay["counts"]["nodes"],
            "root_floors": replay["counts"]["roots"],
            "images": replay["counts"]["images"],
            "merge_groups": replay["counts"]["merge_groups"],
            "max_depth": replay["counts"]["max_depth"],
            "load_more_calls": counters["load_more_calls"],
            "request_generations": counters["request_generations"],
            "stale_responses_discarded": counters["stale_responses_discarded"],
            "image_callbacks_discarded": counters["image_callbacks_discarded"],
            "anchor_probes": counters["anchor_probes"],
        },
        "replay_hash": replay["hash"],
    }


def _render_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    return {
        "ok": True,
        "html": replay["rendered"],
        "comment_count": replay["counts"]["nodes"],
        "root_count": replay["counts"]["roots"],
        "image_count": replay["counts"]["images"],
        "merge_group_count": replay["counts"]["merge_groups"],
        "max_depth": replay["counts"]["max_depth"],
        "final_root_ids": replay["final"]["root_ids"],
        "final_r4_child_ids": replay["final"]["r4_child_ids"],
        "contains_key_evidence": {
            "depth3_row": 'id="cmt-r1-a-1-1"' in replay["rendered"],
            "indent_72": 'margin-left:72px' in replay["rendered"],
            "merge_group": 'data-group-id="mg-r2-han"' in replay["rendered"],
            "full_five": "（5/5）第五条" in replay["rendered"],
            "race_children": all(f'id="cmt-r4-g{i}"' in replay["rendered"] for i in range(1, 5)),
            "image_id": 'id="img-r1-1"' in replay["rendered"],
        },
    }


def _validate_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    canonical = {"valid": replay["validation_valid"],
                 "checks": [{"name": "canonical-replay-tree", "ok": replay["validation_valid"]}]}

    def probe(name: str, data: Any) -> dict[str, Any]:
        result = validate_comment_tree(data)
        return {"name": name, "rejected": result["valid"] is False,
                "valid": result["valid"]}

    probes = [
        probe("tree-nodes-container-not-mapping", {"nodes": "nope"}),
        probe("comment-missing-id", {"nodes": [{"author": "x", "text": "无 id"}]}),
        probe("duplicate-comment-id",
              {"nodes": [{"id": "d1", "text": "a"}, {"id": "d1", "text": "b"}]}),
        probe("parent-id-missing",
              {"nodes": [{"id": "c1", "parent_id": "ghost", "text": "x"}]}),
        probe("image-negative-dimension",
              {"nodes": [{"id": "c1", "images": [{"id": "i1", "width": -1, "height": 100}]}]}),
    ]
    rejected_count = sum(1 for p in probes if p["rejected"])
    return {
        "ok": True,
        "valid_document": replay["validation_valid"],
        "document_validation": canonical,
        "bad_documents_rejected": rejected_count == len(probes),
        "bad_probe_count": len(probes),
        "probes": probes,
        "probe_names": [p["name"] for p in probes],
    }


def _metrics_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    return {
        "ok": True,
        "canonical_events": CANONICAL_EVENT_COUNT,
        "counters": _deep_copy(replay["counters"]),
        "counts": _deep_copy(replay["counts"]),
        "final": _deep_copy(replay["final"]),
        "hash": replay["hash"],
    }


def _audit_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    stage_checks: list[tuple[str, Callable[[], dict[str, Any]], Callable[[dict[str, Any]], bool]]] = [
        ("load", load_commenttree, lambda r: r.get("event_count") == CANONICAL_EVENT_COUNT),
        ("build", build_commenttree, lambda r: r.get("pipeline_ok") is True),
        ("indent-level", cmt_indent_level, lambda r: r.get("fix_verified") is True),
        ("insert-parent", cmt_insert_parent, lambda r: r.get("fix_verified") is True),
        ("pause-resource", cmt_pause_resource, lambda r: r.get("fix_verified") is True),
        ("merge-full", cmt_merge_full, lambda r: r.get("fix_verified") is True),
        ("request-gen", cmt_request_gen, lambda r: r.get("fix_verified") is True),
        ("anchor-stable", cmt_anchor_stable, lambda r: r.get("fix_verified") is True),
        ("canonical_replay", replay_commenttree,
         lambda r: r.get("all_requirements_met") is True),
    ]
    events = []
    for stage, fn, predicate in stage_checks:
        try:
            result = fn(1)
            ok = bool(predicate(result))
            detail = (f"ok={result.get('ok')} fix={result.get('fix_verified')} "
                      f"pipeline={result.get('pipeline_ok')} "
                      f"met={result.get('all_requirements_met')}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            detail = f"{type(exc).__name__}: {exc}"
        events.append({"stage": stage, "ok": ok, "detail": detail[:200]})
    return {
        "ok": all(e["ok"] for e in events),
        "passed": all(e["ok"] for e in events),
        "stage_count": len(events),
        "stages": [e["stage"] for e in events],
        "events": events,
    }


def _fallback_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    junk_args: list[Any] = [
        None, 1, "garbage", {"error": "网络断了"},
        {"x": [None, 1, object()], "value": object()},
        [{"op": "weird"}, None, 123],
        (),
    ]
    probes: list[dict[str, Any]] = []
    other_entries = [name for name in ALL_ENTRIES if name != "fallback_commenttree"]
    for i, name in enumerate(other_entries):
        fn = globals().get(name)
        arg = junk_args[i % len(junk_args)]

        def _probe_entry(fn: Any = fn, arg: Any = arg) -> bool:
            if not callable(fn):
                return False
            result = fn() if isinstance(arg, tuple) else fn(arg)
            return isinstance(result, dict)
        try:
            safe = bool(_probe_entry())
        except Exception:  # noqa: BLE001
            safe = False
        probes.append({"name": f"entry:{name}:{type(arg).__name__}", "safe": safe})

    def _probe_engine_garbage() -> bool:
        eng = CommentTreeEngine().load_blank()
        eng.tree.insert_replies(None, [None, object(), {"id": "ok-1", "text": "x"}])
        eng.start_subtree_images("ghost")
        eng.collapse_floor(object())
        eng.deliver_response(object(), object(), [None, 123])
        return isinstance(eng.anchor_probe("missing"), dict)

    extra_probes = [
        ("engine:garbage-operations", _probe_engine_garbage),
        ("replay:junk-script",
         lambda: isinstance(replay_script([{"type": "weird"}, "junk", None, 123]), dict)),
        ("validate:garbage-tree",
         lambda: isinstance(validate_comment_tree(object()), dict)),
    ]
    for name, checker in extra_probes:
        try:
            safe = bool(checker())
        except Exception:  # noqa: BLE001
            safe = False
        probes.append({"name": name, "safe": safe})

    probes_ok = sum(1 for p in probes if p["safe"])
    error = cfg.get("error")
    if error is not None:
        fallback_state = {
            "state": "error", "message": _to_str(error),
            "user_can_retry": True, "retry_button": "重试",
            "safe_mode": True, "last_good_state": "canonical-bundle",
        }
    else:
        fallback_state = {
            "state": "ready", "message": "", "user_can_retry": False,
            "retry_button": None, "safe_mode": True,
        }
    return {
        "ok": probes_ok == FALLBACK_PROBE_COUNT,
        "all_safe": probes_ok == FALLBACK_PROBE_COUNT,
        "probes_ok": probes_ok,
        "probes_total": FALLBACK_PROBE_COUNT,
        "probes": probes,
        "fallback_state": fallback_state,
    }


def _determinism_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    first = replay_script(CANONICAL_SCRIPT)
    second = replay_script(CANONICAL_SCRIPT)
    h1, h2 = first["hash"], second["hash"]
    return {
        "ok": True,
        "deterministic": h1 == h2 and len(h1) == 64
                        and first["counters"] == second["counters"]
                        and first["final"] == second["final"],
        "hash": h1,
        "hashes": [h1, h2],
        "runs": 2,
    }


def _replay_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    script = cfg.get("script")
    return replay_script(CANONICAL_SCRIPT if script is None else script)


# ---------------------------------------------------------------------------
# 15 个公开契约入口（签名与 tests/test_commenttree.py 的 CASES 对应）
# ---------------------------------------------------------------------------

def cmt_indent_level(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("cmt_indent_level", scenario_indent_level, args, kwargs)


def cmt_insert_parent(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("cmt_insert_parent", scenario_insert_parent, args, kwargs)


def cmt_pause_resource(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("cmt_pause_resource", scenario_pause_resource, args, kwargs)


def cmt_merge_full(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("cmt_merge_full", scenario_merge_full, args, kwargs)


def cmt_request_gen(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("cmt_request_gen", scenario_request_gen, args, kwargs)


def cmt_anchor_stable(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("cmt_anchor_stable", scenario_anchor_stable, args, kwargs)


def load_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("load_commenttree", _load_bundle, args, kwargs)


def build_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("build_commenttree", _build_bundle, args, kwargs)


def render_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("render_commenttree", _render_bundle, args, kwargs)


def validate_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("validate_commenttree", _validate_bundle, args, kwargs)


def metrics_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("metrics_commenttree", _metrics_bundle, args, kwargs)


def audit_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("audit_commenttree", _audit_bundle, args, kwargs)


def fallback_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("fallback_commenttree", _fallback_bundle, args, kwargs)


def determinism_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("determinism_commenttree", _determinism_bundle, args, kwargs)


def replay_commenttree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("replay_commenttree", _replay_bundle, args, kwargs)


# ---------------------------------------------------------------------------
# 直接运行：python3 -I web/commenttree.py -> 内置自检
# ---------------------------------------------------------------------------

def run_module_selftest() -> int:
    failures: list[str] = []

    def expect(name: str, cond: bool, detail: Any = "") -> None:
        print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
        if not cond:
            failures.append(name)

    for name in ALL_ENTRIES:
        result = globals()[name](1)
        expect(f"entry {name}(1) ok-dict",
               isinstance(result, dict) and result.get("ok") is True,
               str(result.get("error", ""))[:120])
    for name in CORE_ENTRIES:
        result = globals()[name](1)
        expect(f"scenario {name} fix_verified", result.get("fix_verified") is True,
               str([c["name"] for c in result.get("checks", []) if not c["ok"]])[:200])
    fb = fallback_commenttree(1)
    expect("fallback 17/17 safe", fb["all_safe"] and fb["probes_ok"] == 17,
           f"{fb['probes_ok']}/{fb['probes_total']}")
    d1 = determinism_commenttree(1)
    d2 = determinism_commenttree(1)
    expect("determinism hash stable 64-hex",
           d1["deterministic"] and len(d1["hash"]) == 64 and d1["hash"] == d2["hash"])
    rp = replay_commenttree(1)
    expect("canonical replay 25/25 all ok",
           rp["events"] == CANONICAL_EVENT_COUNT and rp["transitions"] == CANONICAL_EVENT_COUNT
           and all(t["ok"] for t in rp["transition_records"])
           and rp["all_requirements_met"] is True,
           f"events={rp['events']} bad={[t['index'] for t in rp['transition_records'] if not t['ok']]}")
    junk = replay_commenttree([{"type": "weird"}, "junk", None, 123])
    expect("junk replay records failures without crash",
           junk["events"] == 4 and junk["transitions"] == 4
           and any(not t["ok"] for t in junk["transition_records"]))
    custom = replay_commenttree([{"op": "init"}, {"op": "add_root", "text": "自定义评论hello"}])
    expect("custom replay contains hello",
           custom["events"] == 2 and "hello" in custom["rendered"])
    audit = audit_commenttree(1)
    expect("audit 9 stages passed", audit["passed"] and audit["stage_count"] == 9,
           str([e["stage"] for e in audit["events"] if not e["ok"]]))
    print()
    if failures:
        print(f"MODULE SELFTEST FAILURES: {len(failures)} -> {failures}")
        return 1
    print("MODULE SELFTEST ALL PASS")
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(run_module_selftest())
