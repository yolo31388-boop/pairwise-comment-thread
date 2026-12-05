# pairwise-comment-thread

## 领域

应用开发

## 主题

评论树折叠与加载

## 六条故障 → 六条修复（全部实现在 `web/commenttree.py`，纯标准库）

题面现象与入口一一对应：

1. **缩进按层级计算**（`cmt_indent_level`）：`indent = depth * 24px`，
   引导线固定在 24px 网格（depth=3 → 72px，导轨 `[12,36,60]`）；
   展开第三/四层后，深层之后的外层楼层（`r2` 回到 0、`r1-b` 回到 24）
   不再继承残留游标，也不存在逐级收缩步长。
2. **插入按父节点定位**（`cmt_insert_parent`）：加载更多按 `parent_id`
   写入目标楼层的有序 `child_ids` 与前序子树位置；`r3` 两页 4 条 +
   嵌套 `r3-a` 2 条各归其位，根楼层顺序恒为 `[r1,r2,r3,r4]`；
   父节点缺失拒绝挂载。
3. **折叠按资源暂停**（`cmt_pause_resource`）：折叠 `r1` 时中止/暂停其子树
   3 张图片的加载句柄，折叠期间到达的完成回调全部丢弃；重新展开才恢复；
   图片按宽高比预留盒（如 1200×800 → 300×200），加载完成零重排。
4. **合并按完整列表**（`cmt_merge_full`）：韩梅梅连续 5 条回复合并为
   `mg-r2-han`，组内 `item_ids/items` 保留完整 5 条原文，展开按序全显；
   不同作者打断的边界探针得到 `[2,3]` 两段；旧实现单槽覆盖只剩 `r2-h5`。
5. **请求按代次去重**（`cmt_request_gen`）：每楼层单调代次，快速
   展开/折叠产生 gen1/2/3；乱序到达的 gen2、gen1 过期丢弃，gen3 应用
   4 条，重复投递按 id 去重；最终 `r4` 恰为 `r4-g1..g4` 无重复
   （旧无脑追加得到 16 槽位、仅 4 唯一）。
6. **布局按锚点稳定**（`cmt_anchor_stable`）：媒体预留宽高比盒；折叠
   `r1` 使锚点 `r2` 文档坐标上移 440px，按锚点视口位置修正滚动
   （残余跳动 0；旧路径跳动 440px）；图片加载不改变高度（旧无预留口径
   重排 158/228px 对照）。

除六个场景入口外，还实现 9 个生命周期入口：
`load_commenttree / build_commenttree / render_commenttree /
validate_commenttree / metrics_commenttree / audit_commenttree /
fallback_commenttree / determinism_commenttree / replay_commenttree`，
以及可直接驱动的 `CommentTreeEngine`、`CommentTree`、`GenerationGuard`、
`ResourceManager`、合并规划、布局/锚点与 HTML 渲染。

## 目录

- `web/__init__.py`
- `web/commenttree.py`：完整确定性实现（15 个契约入口 + 引擎 + 自检）
- `tests/test_commenttree.py`：仓库自带 15 个参数化契约用例（`fn(1)` 非空）
- `tests/test_commenttree_behavior.py`：55 个行为断言（六修复精确不变量 + 流水线）
- `/home/zhangfeng/feedback/commenttree_selfcheck/behavior_check.py`：
  仓库外独立自检（94 项检查，纯标准库）
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q                      # 70 passed（15 契约 + 55 行为）
python3 -I web/commenttree.py            # 模块内置自检：MODULE SELFTEST ALL PASS
python3 -I /home/zhangfeng/feedback/commenttree_selfcheck/behavior_check.py
# 结尾 PASS=94 FAIL=0 / ALL PASS，退出码 0
```

所有公开入口对任意垃圾参数（无参 / None / 垃圾 dict / 字符串 / 列表 /
`object()`）都返回 JSON 安全的 `ok` dict，绝不抛异常；`fn(1)` 均返回
`ok is True` 且 `fix_verified is True`（六个场景）。
