# 校园无障碍连廊绕行检索接口与数据

有向边按距离展开无环路径，验证实际走到每道门的到达时刻，再比较坡度、距离和安全余量。

## 请求与回复

`POST /api/campus/route` 传入 `query`、整数 Unix 秒 `at`、可选 `request_id`、`limit`、`revision`、`previous` 和 `options`。`campus` 选择查询区，示例用 `main`。`options.mobility_route_need` 可加边界条件。`ramp_surface_filter` 只能选择发布配置登记的来源。完整可运行请求在 `sample_data/request.json`。

输出结果包含判定时刻、发布版、当前生效版、状态、候选脱落原因与结果凭据。每个 `accessible_route` 都指向明确的行版本。业务测量字段可随记录携带 `crossing_lux`、`surface_width_cm`、`slope_grade_pct`、`signal_delay_seconds`。额外计算值 `crossing_duration_seconds` 的单位是 `seconds`，并注明规则版本和参与计算的观察批次。

搜索尽量使用发布版与请求时刻确定的输入。相同请求标识携带不同内容或跨当前版本重放时返回 409。分页游标随目录版本失效。问答引用以 Unicode 字符位置切取原文。

## 途中续签路线单

师生持已签路线行至半途，可在同一 `POST /api/campus/route` 入口续签一张到原终点的路线单。请求在 `options.renewal` 携带 `route`（原单上的 `accessible_route`）与 `reached_at`（实际到达点），并用 `previous` 引用原单的 `request_id`，另给新的 `request_id`。续签按当前最新发布版重新寻路，并另生成一个发布版记录已走路段的永久撤下。

- 到达点不在所选路线的节点序列上，或报送的路线不在原单上，返回 422；原单不存在返回 409，原单没有可续路线、或到达点已是原终点时同样拒绝续签。
- 已走路段以 `ban` 语义写入 `blocked_objects`，目录任何版本都不再保留，回滚也无法恢复。续签块 `renewal_withdrawal.withdrawn_segments` 列出撤下的边，`withdrawal_revision` 是撤下发布版。
- 已走里程 `walked_m` 只累加原单各段 `meters`，照原单记账，不因重新寻路而重测；`parent_remaining_m` 是原单总里程减去已走里程。
- 通行规则更新封路后，旧单未走的封闭段在续签时由资格筛选排除；续签块以 `closure_detour` 标注是否绕开了旧单上的封闭段。
- 新路线仍接回原终点时 `handoff_at_original_gate=true`，接应人可在原门口等；余程无法接回原终点时状态为 `contact-campus-access`，原因含 `renewal-no-route-to-original-end`，并置 `handoff_rebook_required=true`，需另约接应点。成功接回且新余程比原余程更短时，置 `shorter_than_parent_remaining=true` 并给出 `renewed_remaining_m`。
- 续签块整体纳入 `receipt` 哈希，同一 `request_id` 重放返回同一张续签单。

## 发布与查询状态

持久化采用SQLite WAL 增量链和逐记录倒排变更。`base` 控制预期版本，`operation_id` 使写入可重试。`upsert` 写入完整行，`remove` 从目录中撤下，`ban` 是不可由回滚恢复的撤销。`settings` 是合并进版本配置的完整顶层字段集合。普通有效窗口统一使用左闭右开区间。`POST /api/rollbacks` 需要 `base`、`to` 与 `operation_id`，回滚生成新版本。

`GET /healthz` 返回就绪状态和版本。`GET /routes` 返回已启用接口。读取请求须用 `application/json`，变更通过环境变量配置的操作员凭据授权。成功为 200，校验错误包含 `error` 与 `message`，过期游标和状态冲突为 409。
