"""commenttree 六项修复的仓库内行为测试（在 15 个契约用例之外补充真实断言）。

运行：python -m pytest -q

对应题面给出的六条修复方针：
缩进按层级计算 / 插入按父节点定位 / 折叠按资源暂停 /
合并按完整列表 / 请求按代次去重 / 布局按锚点稳定。

所有魔法数字均来自 web/commenttree.py 的确定性 canonical 夹具；
同一份断言的独立自检在 /home/zhangfeng/feedback/commenttree_selfcheck/behavior_check.py。
"""

import json

import pytest

import web.commenttree as mod

ENTRIES = [
    "cmt_indent_level",
    "cmt_insert_parent",
    "cmt_pause_resource",
    "cmt_merge_full",
    "cmt_request_gen",
    "cmt_anchor_stable",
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

HAN_IDS = [f"r2-h{i}" for i in range(1, 6)]
R4_IDS = [f"r4-g{i}" for i in range(1, 5)]
R1_SUBTREE_IMAGES = ["img-r1-1", "img-r1-2", "img-deep-1"]


# ---------------------------------------------------------------- 契约健壮性

def test_all_entries_listed_in_all_entries():
    assert mod.ALL_ENTRIES == ENTRIES
    assert len(mod.ALL_ENTRIES) == 15


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_demo_return_ok_dict(name):
    result = getattr(mod, name)(1)
    assert isinstance(result, dict)
    assert result.get("ok") is True
    # 所有 fn(1) 结果都是原生 JSON 安全的（外部审计/回放可直接序列化）。
    json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_tolerate_empty_none_and_garbage(name):
    fn = getattr(mod, name)
    assert isinstance(fn(), dict)
    assert isinstance(fn(None), dict)
    assert isinstance(fn({"x": [None, 1, object()], "value": object()}), dict)
    assert isinstance(fn("garbage"), dict)
    assert isinstance(fn([{"op": "weird"}, None, 123]), dict)


# ---------------------------------------------------------------- 1. 缩进按层级

def test_indent_function_is_pure_level_math():
    assert [mod.indent_for_depth(d) for d in range(5)] == [0, 24, 48, 72, 96]
    assert mod.rail_xs_for_depth(0) == []
    assert mod.rail_xs_for_depth(1) == [12]
    assert mod.rail_xs_for_depth(3) == [12, 36, 60]
    assert mod.content_width_for_depth(3) == 648


def test_indent_scenario_canonical_evidence():
    s = mod.cmt_indent_level(1)
    assert s["ok"] is True and s["fix_verified"] is True
    assert s["requirement_id"] == "indent-level"
    f = s["fixed"]
    assert f["indent_step_px"] == 24
    assert f["default_layers"] == 2
    assert f["default_max_depth"] == 1
    assert f["comment_row_count_after_expand"] == 18
    assert f["indent_violations"] == []

    by_id = {t["id"]: t for t in f["indent_table"]}
    # 第四层（展开第三层后再展开）精确对齐 24px 网格。
    assert by_id["r1-a-1-1"] == {
        "id": "r1-a-1-1", "depth": 3, "indent_px": 72,
        "rail_xs": [12, 36, 60], "content_width": 648}
    # 深层分支之后的楼层全部回到各自层级，不继承残留游标。
    assert by_id["r1-a-2"]["indent_px"] == 48
    assert by_id["r1-b"] == {"id": "r1-b", "depth": 1, "indent_px": 24,
                             "rail_xs": [12], "content_width": 696}
    assert by_id["r2"]["indent_px"] == 0 and by_id["r2"]["depth"] == 0
    assert by_id["r4"]["indent_px"] == 0
    assert by_id["r2-h1"]["indent_px"] == 24
    assert all(t["indent_px"] == t["depth"] * 24 for t in f["indent_table"])

    assert f["level_table"] == [
        {"depth": 0, "indent_px": 0, "rail_xs": [], "content_width": 720},
        {"depth": 1, "indent_px": 24, "rail_xs": [12], "content_width": 696},
        {"depth": 2, "indent_px": 48, "rail_xs": [12, 36], "content_width": 672},
        {"depth": 3, "indent_px": 72, "rail_xs": [12, 36, 60], "content_width": 648},
        {"depth": 4, "indent_px": 96, "rail_xs": [12, 36, 60, 84], "content_width": 624},
    ]

    legacy = s["legacy"]
    assert legacy["row_count"] == 18 and legacy["misaligned_count"] == 16
    lby = {t["id"]: t for t in legacy["table"]}
    assert lby["r1-a-1"]["indent_px"] == 42          # 收缩步长：24+18
    assert lby["r1-a-1-1"]["indent_px"] == 80       # 56 + 泄漏 24
    assert lby["r1-b"]["indent_px"] == 48           # 24 + 泄漏
    assert lby["r2"]["indent_px"] == 24             # 根楼层被残留游标顶开
    assert legacy["shrink_levels"]["3"] == 56


def test_engine_visible_rows_indent_matches_depth_everywhere():
    eng = mod.CommentTreeEngine().load_canonical()
    eng.expand_floor("r1-a")
    eng.expand_floor("r1-a-1")
    bad = eng.indent_violations()
    assert bad == []


# ---------------------------------------------------------------- 2. 插入按父节点定位

def test_insert_scenario_canonical_evidence():
    s = mod.cmt_insert_parent(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["root_order_after"] == ["r1", "r2", "r3", "r4"]
    assert f["r3_children_after"] == [
        "r3-a", "r3-b", "r3-c", "r3-d", "r3-e", "r3-f"]
    assert f["r3a_children_after"] == ["r3-a-1", "r3-a-2", "r3-a-3"]
    pos = f["flat_positions"]
    assert pos["r3-a-3"] < pos["r3-b"] < pos["r3-c"]
    assert pos["r3-e"] < pos["r4"]
    assert any(t["id"] == "r3-a-2" and t["depth"] == 2 and t["indent_px"] == 48
               for t in f["nested_view_rows"])
    legacy = s["legacy"]
    assert legacy["result"]["root_ids_after"] == [
        "r1", "r2", "r3", "r4", "r3-c", "r3-d", "r3-e"]
    assert legacy["misplaced_ids"] == ["r3-c", "r3-d", "r3-e"]


def test_store_insert_replies_locates_parent_and_dedupes():
    tree = mod.CommentTree(mod.build_canonical_nodes())
    result = tree.insert_replies("r3", mod.R3_MORE_PAGES[0]["items"])
    assert result["inserted_ids"] == ["r3-c", "r3-d", "r3-e"]
    assert tree.child_id_list("r3") == ["r3-a", "r3-b", "r3-c", "r3-d", "r3-e"]
    assert tree.root_ids() == ["r1", "r2", "r3", "r4"]
    # 重复投递按 id 去重。
    again = tree.insert_replies("r3", mod.R3_MORE_PAGES[0]["items"])
    assert again["inserted_ids"] == []
    assert sorted(again["skipped_duplicate_ids"]) == ["r3-c", "r3-d", "r3-e"]
    # 父节点缺失时拒绝挂到最外层。
    bad = tree.insert_replies("ghost-floor", [mod.make_comment("z-1", "x", "y")])
    assert bad["ok"] is False and bad["reason"] == "parent-missing"
    assert "z-1" not in tree.root_ids()
    # 嵌套父楼层同样精确定位。
    nested = tree.insert_replies("r3-a", mod.R3_A_MORE_PAGE["items"])
    assert nested["inserted_ids"] == ["r3-a-2", "r3-a-3"]
    assert tree.child_id_list("r3-a") == ["r3-a-1", "r3-a-2", "r3-a-3"]


# ---------------------------------------------------------------- 3. 折叠按资源暂停

def test_pause_resource_scenario_canonical_evidence():
    s = mod.cmt_pause_resource(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["subtree_image_ids"] == R1_SUBTREE_IMAGES
    boxes = f["image_boxes"]
    assert boxes["img-r1-1"]["display"] == [300, 200]
    assert boxes["img-r1-2"]["display"] == [147, 220]
    assert boxes["img-deep-1"]["display"] == [293, 220]
    assert all(b["reservation_matches"] for b in boxes.values())

    pause = f["pause"]
    assert pause["paused_ids"] == R1_SUBTREE_IMAGES
    assert pause["aborted_ids"] == R1_SUBTREE_IMAGES
    assert pause["active_before"] == 3 and pause["active_after"] == 0
    assert all(f["states_after_pause"][iid] == "paused" for iid in R1_SUBTREE_IMAGES)
    # 子树之外的图片（r2/r3）不受折叠影响，仍为 pending。
    assert f["states_after_pause"]["img-r2-1"] == "pending"
    assert f["states_after_pause"]["img-r3-1"] == "pending"
    assert len(f["late_callback_results"]) == 3
    assert all(r["applied"] is False and "paused" in r["reason"]
               for r in f["late_callback_results"])
    # 预留盒使图片加载前后布局零重排。
    assert f["layout_heights"]["load_reflow_px"] == 0
    assert f["layout_heights"]["pending"] == f["layout_heights"]["after_loaded"]
    # 重新展开恢复加载。
    assert f["resume"]["resumed_ids"] == R1_SUBTREE_IMAGES
    assert all(v == "loading" for v in f["resume"]["states"].values())

    legacy = s["legacy"]
    assert legacy["collapse"]["abort_called"] is False
    assert all(v == "loaded" for v in legacy["final_states"].values())
    assert legacy["reflow_px"] == 228  # 旧无预留：r1 图片 band 8+220


def test_resource_manager_pause_resume_and_callback_discard():
    eng = mod.CommentTreeEngine().load_canonical()
    started = eng.start_subtree_images("r1")
    assert started == R1_SUBTREE_IMAGES
    assert eng.resources.active_loads() == 3
    pause = eng.collapse_floor("r1")
    assert pause["active_after"] == 0 and len(pause["aborted_ids"]) == 3
    rec = eng.complete_image("img-r1-1")
    assert rec["applied"] is False
    assert eng.resources.state_map()["img-r1-1"] == "paused"
    assert eng.resources.counters["callbacks_discarded"] == 1
    resumed = eng.expand_floor("r1")["resources_resumed"]
    assert resumed == R1_SUBTREE_IMAGES
    assert eng.complete_image("img-r1-1")["applied"] is True
    assert eng.resources.state_map()["img-r1-1"] == "loaded"


# ---------------------------------------------------------------- 4. 合并按完整列表

def test_merge_full_scenario_canonical_evidence():
    s = mod.cmt_merge_full(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    g = f["group"]
    assert g["id"] == "mg-r2-han"
    assert g["author_id"] == "u-han" and g["item_count"] == 5
    assert g["item_ids"] == HAN_IDS
    assert f["full_item_texts"] == mod.HAN_REPLY_TEXTS
    assert f["expanded_view_ids"] == HAN_IDS
    assert f["expanded_view_texts"] == mod.HAN_REPLY_TEXTS
    assert f["boundary_probe"]["group_sizes"] == [2, 3]
    assert f["boundary_probe"]["group_items"] == [
        ["p-a1", "p-a2"], ["p-a3", "p-a4", "p-a5"]]
    assert f["idempotent_replan"] is True
    assert f["collapsed_view"]["standalone_children"] == ["r2-pre", "r2-post"]

    legacy = s["legacy"]
    assert legacy["han_bucket"]["item_ids"] == ["r2-h5"]
    assert legacy["han_bucket"]["items"][0]["text"] == mod.HAN_REPLY_TEXTS[4]
    assert legacy["lost_item_ids"] == ["r2-h1", "r2-h2", "r2-h3", "r2-h4"]


def test_merge_planner_keeps_full_list_and_boundaries():
    tree = mod.CommentTree([
        mod.make_comment("p", "楼主", "t"),
        mod.make_comment("a1", "甲", "A1", author_id="u-a", parent_id="p"),
        mod.make_comment("a2", "甲", "A2", author_id="u-a", parent_id="p"),
        mod.make_comment("b1", "乙", "B1", author_id="u-b", parent_id="p"),
        mod.make_comment("a3", "甲", "A3", author_id="u-a", parent_id="p"),
    ])
    groups = mod.plan_consecutive_merges(tree, "p")
    # 只有连续 2 条的同作者段成组；前后的单条不组成合并组。
    assert [g["item_count"] for g in groups] == [2]
    assert groups[0]["item_ids"] == ["a1", "a2"]
    # 单条不成组；两段连续同作者分别成组的完整探针。
    tree2 = mod.CommentTree([
        mod.make_comment("p2", "楼主", "t"),
        mod.make_comment("x1", "甲", "X1", author_id="u-x", parent_id="p2"),
        mod.make_comment("x2", "甲", "X2", author_id="u-x", parent_id="p2"),
        mod.make_comment("y1", "乙", "Y1", author_id="u-y", parent_id="p2"),
        mod.make_comment("x3", "甲", "X3", author_id="u-x", parent_id="p2"),
        mod.make_comment("x4", "甲", "X4", author_id="u-x", parent_id="p2"),
        mod.make_comment("x5", "甲", "X5", author_id="u-x", parent_id="p2"),
    ])
    groups2 = mod.plan_consecutive_merges(tree2, "p2")
    assert [g["item_ids"] for g in groups2] == [["x1", "x2"], ["x3", "x4", "x5"]]
    assert all(len(g["items"]) == g["item_count"] for g in groups2)


# ---------------------------------------------------------------- 5. 请求按代次去重

def test_request_gen_scenario_canonical_evidence():
    s = mod.cmt_request_gen(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["generations"] == {"g1": 1, "g2": 2, "g3": 3, "current": 3}
    assert [(d["gen"], d["reason"]) for d in f["delivery_log"]] == [
        (2, "stale-generation"),
        (3, "applied"),
        (3, "duplicate-ids-dedup"),
        (1, "stale-generation"),
    ]
    log = f["delivery_log"]
    assert log[0]["discarded"] is True and log[0]["added_ids"] == []
    assert log[1]["added_ids"] == R4_IDS
    assert log[2]["added_ids"] == [] and log[2]["duplicate_ids"] == R4_IDS
    assert log[3]["discarded"] is True
    assert f["final_child_ids"] == R4_IDS and f["duplicate_count"] == 0
    assert f["rendered_view_ids"] == R4_IDS
    assert f["counters"]["request_generations"] == 3
    assert f["counters"]["responses_delivered"] == 4
    assert f["counters"]["stale_responses_discarded"] == 2
    assert f["counters"]["duplicate_ids_skipped"] == 4
    legacy = s["legacy"]
    assert legacy["final"] == {"length": 16, "unique_count": 4}
    assert legacy["duplicate_extra"] == 12


def test_generation_guard_unit_behavior():
    tree = mod.CommentTree(mod.build_canonical_nodes())
    guard = mod.GenerationGuard()
    g1 = guard.begin("r4")
    g2 = guard.begin("r4")
    assert (g1, g2) == (1, 2) and guard.is_current("r4", 2)
    assert not guard.is_current("r4", 1)
    stale = guard.deliver(tree, "r4", 1, mod.R4_CHILDREN)
    assert stale["discarded"] is True and stale["reason"] == "stale-generation"
    assert tree.child_id_list("r4") == []
    applied = guard.deliver(tree, "r4", 2, mod.R4_CHILDREN)
    assert applied["applied"] is True and tree.child_id_list("r4") == R4_IDS
    dup = guard.deliver(tree, "r4", 2, mod.R4_CHILDREN)
    assert dup["added_ids"] == [] and len(dup["duplicate_ids"]) == 4


# ---------------------------------------------------------------- 6. 布局按锚点稳定

def test_anchor_stable_scenario_canonical_evidence():
    s = mod.cmt_anchor_stable(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    c = f["correction"]
    assert c["anchor_id"] == "r2"
    assert c["viewport_top_desired"] == 40
    assert c["doc_top_before"] == 486 and c["doc_top_after"] == 46
    assert c["top_delta"] == -440
    assert c["scroll_y_before"] == 446
    assert c["scroll_y_corrected"] == 6 and c["clamped_to_zero"] is False
    assert c["residual_jump_fixed"] == 0
    assert c["viewport_top_after_fixed"] == 40
    assert c["viewport_top_after_naive"] == -400
    assert c["naive_jump_px"] == 440
    assert c["delta_scroll"] == -440
    probe = f["image_load_probe"]
    assert probe["image_id"] == "img-r2-1"
    assert probe["load_result"]["size"] == [300, 150]
    assert probe["top_shift_px"] == 0 and probe["load_reflow_px"] == 0
    assert f["legacy_image_reflow_px"] == 158
    assert f["collapse_pause"]["paused_ids"] == R1_SUBTREE_IMAGES


def test_anchor_preserve_math_and_clamp():
    before = [{"id": "a", "cid": "a", "top": 100, "bottom": 140, "height": 40},
              {"id": "r2", "cid": "r2", "top": 500, "bottom": 560, "height": 60}]
    anchor = {"anchor_id": "r2", "row_id": "r2", "doc_top": 500,
              "viewport_top": 80, "scroll_y": 420}
    after = [{"id": "r2", "cid": "r2", "top": 120, "bottom": 180, "height": 60}]
    rep = mod.preserve_anchor(anchor, before, after)
    assert rep["top_delta"] == -380
    assert rep["scroll_y_corrected"] == 40 and rep["residual_jump_fixed"] == 0
    assert rep["naive_jump_px"] == 380
    # 修正滚动为负时钳到 0，并如实报告残余跳动。
    after_tiny = [{"id": "r2", "cid": "r2", "top": 30, "bottom": 90, "height": 60}]
    rep2 = mod.preserve_anchor(anchor, before, after_tiny)
    assert rep2["scroll_y_raw_corrected"] == -50
    assert rep2["scroll_y_corrected"] == 0 and rep2["clamped_to_zero"] is True
    assert rep2["residual_jump_fixed"] == 50


# ---------------------------------------------------------------- 生命周期流水线

def test_load_bundle():
    r = mod.load_commenttree(1)
    assert r["ok"] is True
    assert r["event_count"] == 25
    assert r["file_count"] == 6
    assert [f["name"] for f in r["files"]] == [
        "threads.jsonl", "comments.json", "tree.json", "layout.json",
        "requests.jsonl", "manifest.json"]
    assert all(r["config"][key] for key in mod.PIPELINE_CONFIG)
    assert len(r["replay_hash"]) == 64


def test_build_bundle_aggregates_six_requirements():
    r = mod.build_commenttree(1)
    assert r["pipeline_ok"] is True
    assert r["all_requirements_met"] is True
    assert r["summary"]["requirements_met"] == 6
    assert r["summary"]["canonical_events"] == 25
    assert {item["id"] for item in r["requirements"]} == set(mod.REQUIREMENT_IDS)
    assert r["summary"]["comment_nodes"] == 29
    assert r["summary"]["load_more_calls"] == 3
    assert r["summary"]["request_generations"] == 3


def test_render_bundle_html_evidence():
    r = mod.render_commenttree(1)
    assert r["comment_count"] == 29
    assert r["root_count"] == 4
    assert r["image_count"] == 5
    assert r["merge_group_count"] == 1
    assert r["max_depth"] == 3
    assert all(r["contains_key_evidence"].values())
    html = r["html"]
    assert 'id="cmt-r1-a-1-1"' in html
    assert 'data-depth="3"' in html and "margin-left:72px" in html
    assert 'id="mg-r2-han"' in html and 'data-item-count="5"' in html
    assert "（5/5）第五条" in html
    assert all(f'id="cmt-r4-g{i}"' in html for i in range(1, 5))
    assert 'id="img-r1-1"' in html and "max-width:100%" in html


def test_validate_bundle_and_bad_probes():
    r = mod.validate_commenttree(1)
    assert r["valid_document"] is True
    assert r["bad_probe_count"] == 5
    assert r["bad_documents_rejected"] is True
    assert all(p["rejected"] for p in r["probes"])
    assert [p["name"] for p in r["probes"]] == [
        "tree-nodes-container-not-mapping",
        "comment-missing-id",
        "duplicate-comment-id",
        "parent-id-missing",
        "image-negative-dimension",
    ]


def test_metrics_counters_are_stable_and_truthful():
    r = mod.metrics_commenttree(1)
    assert r["counters"] == {
        "events": 25,
        "expands": 3,
        "collapses": 3,
        "group_expands": 1,
        "group_collapses": 1,
        "load_more_calls": 3,
        "comments_inserted": 10,
        "merge_groups": 1,
        "merged_items": 5,
        "image_loads_started": 3,
        "image_aborted": 3,
        "image_callbacks_discarded": 3,
        "image_resumed": 3,
        "image_loaded": 3,
        "request_generations": 3,
        "responses_delivered": 4,
        "stale_responses_discarded": 2,
        "duplicate_ids_skipped": 4,
        "anchor_probes": 1,
        "indent_violations": 0,
    }
    assert r["counts"] == {"nodes": 29, "roots": 4, "images": 5,
                          "merge_groups": 1, "max_depth": 3}


def test_audit_nine_stages():
    r = mod.audit_commenttree(1)
    assert r["passed"] is True
    assert r["stage_count"] == 9
    assert r["stages"] == mod.PIPELINE_STAGES
    assert [e["stage"] for e in r["events"]] == mod.PIPELINE_STAGES
    assert all(e["ok"] for e in r["events"])


def test_fallback_probes_and_error_state():
    r = mod.fallback_commenttree(1)
    assert r["all_safe"] is True
    assert r["probes_ok"] == r["probes_total"] == 17
    err = mod.fallback_commenttree({"error": "网络断了"})
    assert err["fallback_state"]["user_can_retry"] is True
    assert err["fallback_state"]["retry_button"] == "重试"
    assert err["fallback_state"]["message"] == "网络断了"


def test_determinism_cross_call_hash():
    d1 = mod.determinism_commenttree(1)
    d2 = mod.determinism_commenttree(1)
    assert d1["deterministic"] is True
    assert len(d1["hash"]) == 64
    assert d1["hashes"][0] == d1["hashes"][1]
    assert d1["hash"] == d2["hash"]


def test_replay_canonical_script():
    r = mod.replay_commenttree(1)
    assert r["events"] == 25
    assert r["transitions"] == 25
    assert all(t["ok"] for t in r["transition_records"])
    assert r["all_requirements_met"] is True
    assert r["final"]["root_ids"] == ["r1", "r2", "r3", "r4"]
    assert r["final"]["r3_child_ids"] == [
        "r3-a", "r3-b", "r3-c", "r3-d", "r3-e", "r3-f"]
    assert r["final"]["r3a_child_ids"] == ["r3-a-1", "r3-a-2", "r3-a-3"]
    assert r["final"]["r4_child_ids"] == R4_IDS
    assert r["final"]["han_group_item_ids"] == HAN_IDS
    assert len(r["hash"]) == 64
    assert "（5/5）第五条" in r["rendered"]


def test_replay_custom_and_junk_scripts():
    custom = mod.replay_commenttree([
        {"op": "init"}, {"op": "add_root", "text": "自定义评论hello"}])
    assert custom["events"] == 2 and custom["transitions"] == 2
    assert "hello" in custom["rendered"]
    junk = mod.replay_commenttree([{"type": "weird"}, "junk", None, 123])
    assert junk["events"] == 4 and junk["transitions"] == 4
    assert any(not t["ok"] for t in junk["transition_records"])
    assert isinstance(junk["transition_records"][1]["ok"], bool)


def test_module_direct_selftest_passes():
    assert mod.run_module_selftest() == 0
