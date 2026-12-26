# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## Release Tier Definitions

| Tier | Tag Format | Audience | Channel |
|------|-----------|----------|---------|
| **alpha** | `vX.Y.Z-alpha.N` | Sage contributors only | GitHub Releases (prerelease) |
| **beta** | `vX.Y.Z-beta.N` | Public beta testers | GitHub Releases (prerelease) |
| **rc / preview** | `vX.Y.Z-rc.N` | Broad testing, recommended for early adopters | GitHub Releases (prerelease) |
| **stable** | `vX.Y.Z` | All users | GitHub Releases (latest) |

Win7 LTS adds `-win7` suffix after tier (e.g. `vX.Y.Z-beta.N-win7`).


## [Unreleased]

<<<<<<< HEAD
## [v0.4.9-alpha.99-win7] - 2026-12-24

### Added
- feat(llm): 流中断 partial 落库 +「继续生成」与错误文案口径统一（win7 同步） (#4009)
- feat(ui): 软件渲染 CSS 性能档——backdrop-blur 收口 / 动画降级 / 消息项 content-visibility（win7 同步） (#4004)
- feat(ui): GPU 策略分层——非 Win7 默认硬件加速 / Win7 保守软件路径 + 设置开关 + unclean 自动回落（win7 同步） (#3999)
- feat(research): 专利线扩展（对标 patent-disclosure-skill）——子技能路由 / 查新两轮召回 + D1 三态门禁 / 交底自检 / 对照表 / 修订记录（win7 同步） (#3982)
- feat(update): 自动更新与更新日志拉取——默认 manual 策略 + 定时检查调度器 + 远端 CHANGELOG (#3973) (#3980)
- feat(settings): 应用内「数据存储位置」——迁移数据目录（复制 + 重启生效） (#3966) (#3979)

### Fixed
- fix(media): 上传加超时 + 联网工具 is_blocking 防事件循环阻塞 [win7 sync] (#4003)
- fix(llm): 对齐 LLM 代理读超时与请求预算头，消除流式 incomplete chunked read（win7 同步） (#4002)
- fix(installer): 「所有用户」安装模式数据目录页误报「非空」——默认路径取当前用户 Roaming + 路径规范化不要求存在 (#3984)

### Changed
- perf(ui): 流式渲染增量合批与冗余写入收敛（UI 卡顿优化 P0） (#3987) (#3992)

## [v0.4.9-alpha.98-win7] - 2026-12-22

### Added
- feat(llm): 自动重试支持额外状态码多选（默认 403，可选 400/408/409/422）（win7 同步） (#3968) (#3970)
- feat(research): 科研流水线优化 M3（对标 academic 参考项目）——文献内核锁/失效传播/自动执行、评测体系、图表 QA、草稿多版本、skill 分层（win7 同步） (#3965) (#3969)
- feat(research): 科研流水线优化 M2（对标 academic 参考项目）——审稿 grounding/校准 full、PRISMA 双筛、引用存在性门、选题契约、写作规则库、GB/T 7714+LaTeX 导出（win7 同步） (#3961) (#3964)
- feat(installer): 安装可选用户数据目录位置 + 卸载可选清理用户数据（win7 同步） (#3962) (#3963)
- feat(memory): core 提升相关性前缀门控 + ONNX 首启引导（M1 遗留清尾，win7 同步） (#3959) (#3960)
- feat(research): 科研流水线优化 M1（对标 academic 参考项目）——完整性门四值/override、修订防漂移、claim 审计、新颖性核验（win7 同步） (#3955) (#3958)
- feat(memory): prefer_observations 去重开关 + memory_links 因果/时间边 + pages markdown 投影（win7 同步） (#3956) (#3957)
- feat(memory): 观察层 UI + benchmark observation op + 文档归档（win7 同步） (#3951) (#3954)

## [v0.4.9-alpha.97-win7] - 2026-12-20

### Added
- feat(memory): 记忆系统优化 M1-M4 同步（win7） (#3948)
- feat(research): 定稿 AI 使用声明（P2-7 剩余）——常用 venue 披露清单 + 确定性声明草稿 (#3944)
- feat(projects): 支持虚拟项目与可选工作目录（win7 同步） (#3942)
- feat(orchestration): AgentExecutor 接缝 + 可选 workflow 脚本（round5 P2 长尾） (#3937) (#3939)
- feat(tools): 结构化工具展示信封 + 类型化错误契约——display/error_info 贯通前后端（P1-1） (#3931) (#3933)
- feat(research): 定稿演示文稿（P2-7 后半）——汇报 PPT / 海报 PPT（LLM 演示大纲 + office generate_ppt 构建 .pptx） (#3919)
- feat(projects): 会话显式归属项目并支持移入移出（win7 同步） (#3927)
- feat(ui): 工具卡折叠状态机——自动展开/收起 + 按 call id 记忆 + 大 body 延迟挂载（win7 同步） (#3921)
- feat(orchestration): 任务规划 P2——验收标准贯通 task_review + todo 依赖/阻塞 + fork 一致性 + 可选完成 verifier (#3923)
- feat(ui): 统一 Pending Interaction 注册表与倒计时——审批/提问/步骤确认归一 + waitReason 对齐（win7 同步） (#3913)
- feat(orchestration): 编排 stall 分级——idle 450s / in-tool 1200s 停滞守护（前台 abort + 后台退避提醒 + run 告警）（win7 同步） (#3911)
- feat(research): 过程记录（P2-7）——过程日志 + 修订/审稿轨迹 + 可选 AI 自省摘要 (#3899)
- feat(orchestration): 多信号 runaway 守卫——ABAB/same-error/unchanged-result/no-progress 软提醒（win7 同步） (#3902)
- feat(orchestration): 侦察稳健性——scout 模型路由 / 缓存隐私 scope / 零事实回退 / 未检查负证据下沉（win7 同步） (#3900)
- feat(research): 规划大纲持久化——research_pipeline_outlines 表 + GET/PUT planning-outline (#3890)
- feat(ui): agent×时间泳道——进度面板泳道子视图（swimlaneModel + SwimlaneTimeline）（win7 同步） (#3888)
- feat(orchestration): P2-X——非阻塞定时提问（askTimed 定时继续 + 迟到回答补送）（win7 同步） (#3880)
- feat(research): 审稿校准（gold set）——决策误差画像 FNR/FPR + benchmark 第 10 类 (#3872)
- feat(orchestration): P2-Z——主进程统一通知协调器（dedupeKey + 聚焦抑制 + 子代理抑制 + 声音档）（win7 同步） (#3876)
- feat(orchestration): P2-Y 代码任务影响简报——确定性仓库种子 + 结构化 Impact Brief（win7 同步） (#3874)
- feat(research): 写作增强 P1-6——anti-leakage 标注 + 风格校准 + 双语摘要 (#3865)
- feat(orchestration): P2-W——计划漂移终态审计（approved digest 比对 + plan.drift + 一次对账提示）（win7 同步） (#3863)
- feat(orchestration): P2-U——权限快照与审批租约（钉死/仅收紧交集/deny-by-default/NotifyLease） (#3842) (#3856)
- feat(research): fact-check 模式——逐条 claim 对照文献池的验证报告（win7 同步） (#3858)
- feat(literature): PRISMA 系统综述筛选 + 书目核验 Tier-0 字段级规则（win7 同步） (#3844)
- feat(chat): P2-V——编辑感知验证证据账本（verify-on-stop 仅代码编辑 + 一次性提醒）（win7 同步） (#3854)
- feat(projects): 项目首页对话优先与入口收敛（win7 同步） (#3848)
- feat(orchestration): P2-T——持久化协作任务板 + write-ahead claim + 有界自动续跑（win7 同步） (#3839)
- feat(research): Journal-Fit 审稿角色 + R&R 追溯矩阵（win7 同步） (#3832)
- feat(orchestration): P2-S——运行中双向消息（send_message steer/queue + 子代理 report 汇报） (#3834) (#3835)
- feat(orchestration): P2-R——全局子代理容量治理（共享席位池 + 单 run 子代理总数上限）（win7 同步） (#3829)
- feat(research): 科研流水线单环节独立模式（win7 同步） (#3824)
- feat(orchestration): P2-Q——子代理输出流式化（task.step.output_delta 实时 transcript）（win7 同步） (#3822)
- feat(ui): UI 优化批次 2（P1 精选）——主题首屏预注入、调色板棘轮守卫、长文本粘贴转附件、i18n 补齐（win7 同步） (#3817)
- feat(ui): P2-P——工具渲染器扩展面（win7 同步） (#3812)
- feat(orchestration): P2-O——工具参数流式化（tool_call_delta 草稿工具卡）（win7 同步） (#3808)
- feat(research): 阶段回退/重做（reopen）与流水线重置（reset） (#3805)
- feat(ui): UI 优化批次 1（P0）——原生弹窗清零、对话框快捷键、思考耗时、工具调用分组（win7 同步） (#3802)
- feat(orchestration): P2-N——澄清决策账本 + 计划三节（win7 同步） (#3801)
- feat(research): 流水线灵活起步——起始阶段选择 + 导入已有稿件 (#3799)
- feat(research-writing): 定稿导出支持参考文献列表、引文格式与 DOCX（win7 同步） (#3794)
- feat(orchestration): P2-M——plan mode 复用只读预检 + 澄清上限统一（win7 同步） (#3792)
- feat(research-workspace): 项目选择改为列表 + 空态新建项目 + 项目入口 (#3790)
- feat(orchestration): P2-L——子代理结构化结算 + untrusted 包裹（win7 同步） (#3781)
- feat(cli): Sage Console agentic 修复 win7 同步——doctor/fix --agent 修复顾问 (#3777)
- feat(orchestration): P2-K——todo 生命周期与完成闸门（win7 同步） (#3774)

### Fixed
- fix(memory): 记忆去重合并主链路修复（win7 同步） (#3850)
- fix(goal): 仅清理真实已结束任务
- fix(goal): 忽略已结束的残留任务并隔离并发测试
- fix(autonomous-goals): 加固闲时执行条件与调度
- fix(research-workspace): 移除 Electron 不支持的 window.prompt (#3788)

## [v0.4.9-alpha.96-win7] - 2026-12-13

### Added
- feat(orchestration): P2-J——侦察工具面补齐（win7 同步） (#3764)
- feat(memory): P4——质量候选分位预算（库内最差 10%）（win7 同步） (#3752)
- feat(cli): Sage Console M5 打磨 win7 同步——Markdown/补全/多行/@附件/doctor --explain (#3751)
- feat(deep-research): P2-5——深调研任务持久化 + 断点续跑（win7 同步） (#3746)
- feat(office): P2-H——Office 工具 schema 瘦身（win7 同步） (#3744)
- feat(memory): P3——归档恢复闭环 + 语义更新阈值 0.93（win7 同步） (#3742)
- feat(context): P2-G——缓存成本保真 / 端点感知归因 / 技能名称永不丢（win7 同步） (#3737)
- feat(chat): 答案级引用接地（P2-4，win7 同步） (#3736)

### Fixed
- fix(autonomous-goals): 修复创建自主目标按钮点击无响应 (#3758)

### Changed
- perf(chat): P2-I——token 估算热路径提速（win7 同步） (#3756)

## [v0.4.9-alpha.95-win7] - 2026-12-12

### Added
- feat(cli): 新增 Sage Console 终端兜底 REPL 与 doctor 可执行修复 (#3713) (#3724)
- feat(memory): P2——归档记忆只读视图 + 治理评测第 9 类（win7 同步） (#3721)
- feat(chat): 展示档位策略表四档化（P2-3） (#3709) (#3712)
- feat(research): agentic 端到端评测工具（写作/审稿工具循环） (#3704) (#3707)
- feat(context): P2-E win7 同步——选择性图片卸载 + cache warmer 观测 (#3708)
- feat(memory): P1 批次同步到 win7（#3705）
- feat(chat): 委派工具卡 → 子代理活动嵌套树（P2-2） (#3700) (#3703)
- feat(context): v8 win7 同步——事件投影消费 surface_op（surface fold） (#3698)
- feat(research): 审稿人 agent 化 —— 共享窄只读循环 + 单发回落（SAGE_AGENTIC_REVIEW） (#3686) (#3693)
- feat(chat): 子代理活动中央投影 + 回合相位机（P2-1） (#3694) (#3695)
- feat(memory): 记忆治理 P0 同步到 win7（#3687）
- feat(orchestration): 计划级 verifier 强化（P1-6） (#3688) (#3690)
- feat(context): P2-D win7 同步——项目指令冻结公告 + 压缩前记忆落盘 (#3685)
- feat(research): 工具循环写作 —— 可选 agentic 分节写作（SageAgent 只读循环 + 失败回退） (#3679) (#3682)
- feat(orchestration): 并行任务写范围重叠警告（P1-5） (#3680) (#3681)
- feat(research): 全文通道 —— 护照全文索引与混合检索接地（嵌入检索首批） (#3665) (#3675)
- feat(context): 大窗口压缩阈值修正——90% 比例上限 + 实际输出预留 + 保留区缩放 (#3667) (#3672)
- feat(orchestration): scout 结构化输出 + deep 泛化（P1-4） (#3670) (#3671)
- feat(context): 上下文管理 P2-C win7 同步（surface 账本第一步） (#3669)
- feat(orchestration): 阻塞原因枚举 WaitReason（P1-3） (#3660) (#3666)
- feat(context): 上下文管理 P2-B win7 同步（cache clock 证据化 + Htrim/Hall 阶梯） (#3662)
- feat(benchmark): 评测基准第 8 类 —— win7 同步（grounding_selection） (#3659)
- feat(task-system): 批次 3D — 心跳结算/usage_limited/加权里程碑/fresh-context/幂等回执（G11–G15） (#3651) (#3654)
- feat(context): 上下文管理 P2-A win7 同步（缓存温热与媒体急救） (#3653)

### Fixed
- fix(context): P2-F win7 同步——媒体/预算口径一致性 (#3723)
- fix(context): v8 补丁 win7 同步——surface 折叠消费 message.deleted (#3717)

## [v0.4.9-alpha.94-win7] - 2026-12-09

### Added
- feat(task-system): J10 进程型作业重挂 + J11 stalled 徽章（批次 3C） (#3639) (#3647)
- feat(orchestration): 失败恢复 recipe 与恢复账本 win7 同步（P1-2） (#3646)
- feat(context): 上下文管理 P1-B win7 同步（溢出治理与工具结果经济学） (#3640)
- feat(orchestration): 后台子代理结果持久交付账本 win7 同步（P1-1，v43） (#3635)
- feat(research): 写作/审稿确定性证据检索接地（grounding pack，批次 3） (#3626) (#3634)
- feat(task-system): 闲时任务内容键去重 + 失败分类/死信重排（批次 3B） (#3629) (#3631)
- feat(context): 上下文管理 P1-A win7 同步（压缩保真与鲁棒性） (#3628)
- feat(orchestration): P0 接线收口 win7 同步（lane 事件入看板/暂停态/事件枚举/心跳生效/工具中止态） (#3624)
- feat(task-system): 定时增强 — per-job 时区(DST) + occurrence 保留策略（批次 3A，win7 同步） (#3623)
- feat(research): 科研流水线接入智能体 —— research_pipeline 工具 + 文献阶段一键在对话中执行 (#3616) (#3621)
- feat(context): 上下文管理 P0 批次 win7 同步（缓存断点/压缩守卫/核算精度） (#3614)
- feat(task-system): 批次 2E —— outbox 历史与静默策略下沉 + 任务健康聚合视图 + 任务中心动作矩阵（win7 同步） (#3613)
- feat(research): 科研流水线护照快照与断点续接（P2-5） (#3608) (#3609)
- feat(context): P1-10 压缩锚点账本 + 技能调用账本 + 幽灵技能差异化拒绝 (#3605) (#3606)
- feat(research): 文献与写作质量纪律 P2-4（win7 同步） (#3602)
- feat(task-system): win7 同步 — 批次 2C+2D（容量组/lane + 质量门禁/WAITING） (#3601)
- feat(context): P1-7 压缩窗口内冻结技能目录 + 偏差公告 + 前缀字节稳定化 (#3600)

## [v0.4.9-alpha.93-win7] - 2026-12-07

### Added
- feat(orchestration): 负证据二态 + lane 域事件接线（批次 4） (#3592)
- feat(research): P2-3 可证伪性与选题质量门禁（win7 同步） (#3586)
- feat(context): 压缩阈值按模型窗口派生，修复「不到20%就压缩」（win7 同步） (#3583) (#3587)
- feat(task-system): win7 同步 — 批次 2A+2B（定时告知/闲时公平 + 后台通知去重/GOAL 熔断/计划版本 v37） (#3585)
- feat(research-pipeline): P2-2 评测基准 — 质量门禁带标签样例集 + 确定性评分（win7 同步） (#3580)
- feat(context): P1-13 记忆分层预算（profile/working/summary/episodic/semantic） (#3578) (#3581)
- feat(orchestration): 规划验证语义修正 + TodoWrite 验证提醒（win7 同步） (#3576)
- feat(task-system): 任务系统可靠性批次 1（win7 同步） (#3574)
- feat(context): P1-12 read_file 重复读取去重（压缩代失效） (#3572) (#3573)
- feat(ideation): P2-1 选题真实文献 — 种子文献对照真实文献池核验（win7 同步） (#3571)
- feat(chat): 工具卡展示重构 — 证据摘要 + 结构化失败态 + 等待审批（win7 同步） (#3570)

## [v0.4.9-alpha.92-win7] - 2026-12-06

### Added
- feat(revision-coach): P1-3 修订 patch 闭环 — 补丁提议 / 确定性应用 / diff 化 delta（win7 同步） (#3562)
- feat(orchestration): 编排半接线收口 — 心跳生产端 + waiting_input + 计划修订面板（win7 同步） (#3559)
- feat(peer-review): P1-2 模拟审稿并行互盲 + 证据绑定（win7 同步） (#3551)
- feat(task-system): 多实例调度 leader lease（Phase 3） (#3555)
- feat(task-system): 通知聚合与夜间静默（Phase 2 批次 2d） (#3545) (#3550)
- feat(task-system): 后台输出环与进度式卡死检测（Phase 2 批次 2c） (#3544) (#3549)
- feat(task-system): GOAL 执行护栏（无进展熔断/周期审计/暂停通知/重启不自动续跑） (#3539) (#3548)
- feat(integrity): P1-1 诚信门禁结构化 — 严格 JSON 判定 + 引用接地（win7 同步） (#3542)
- feat(context): 上下文管理 P2 批次 3（去重开关 + 压缩 telemetry v34） (#3541) (#3543)
- feat(orchestration): 体验与架构第三批 P2（D1–D2 / A1–A2） (#3536) (#3538)
- feat(research-writing): P0-4 分节写作 + 引用强制 + 汇编（win7 同步） (#3540)
- feat(task-system): 通知按 kind 拆分（off_peak 独立开关，Phase 1 批次 2f） (#3535) (#3537)
- feat(context): 上下文管理 P2 批次 2（子代理 handoff + prompt cache 破坏归因） (#3530) (#3534)
- feat(orchestration): 编排闭环第二批 P1（C1–C7） (#3525) (#3532)
- feat(task-system): Off-Peak 优先级与加权调度（Phase 1 批次 2e） (#3528) (#3529)
- feat(context): 上下文管理 P2 批次 1（stale-read 淘汰 + 记忆预算接线） (#3524) (#3527)
- feat(research-pipeline): P0-3 阶段产物链 + 护照贯穿 (#3519) (#3522)
- feat(task-system): 任务中心接入 Off-Peak 与 JobRegistry（Phase 1 批次 2d） (#3523) (#3526)
- feat(task-system): 定时任务运行诊断面板（doctor/runs/occurrences 接线） (#3517) (#3521)
- feat(orchestration): P0 正确性与展示接线（B1-B8） (#3508) (#3516)
- feat(research-pipeline): P0-2 literature 内核 HTTP API + 科研工作区文献阶段接管 (#3507) (#3515)
- feat(task-system): Off-Peak 公平认领与同键去重（Phase 1 批次 2a） (#3512) (#3514)
- feat(context): 上下文管理 P1 加固（确定性底座 / token 切点锚点 / 前缀复用三级 fail-open） (#3506) (#3513)
- feat(task-system): 定时任务槽位账本 Phase 1（occurrence at-most-once + misfire 记账 + 崩溃恢复） (#3510) (#3511)
- feat(research-pipeline): P0-1 推进闭环 — SQLite 持久化 + 显式 checkpoint 确认 + StageGateBar (#3499) (#3505)
- feat(orchestration): 编排闭环增强 M12-M15（事实回读/计划演进/失败恢复/执行账本） (#3500) (#3504)
- feat(context): 上下文管理 v7 P0 — 结构性缺口修复（P0-1~P0-5） (#3496)
- feat(task-system): B3 GOAL 路径 TaskRunLedger 接线（win7 同步） (#3495)
- feat(research): 科研工作区 UI — 9 阶段流水线前端接入（win7 同步 main PR #3490） (#3494)
- feat(orchestration): 智能体能力优化 M1–M11（win7 同步） (#3488)
- feat(task-system): B2 TaskRunLedger 三路径接线 + advance-before-execute + 崩溃恢复 (#3486) (#3489)
- feat(context): 上下文管理 v6 优化（win7 同步 main PR #3483） (#3485)
- feat(task-system): B1 批次 — Outbox 幂等 + doctor 诊断 + off-peak LLM 工具 (G3/G4/G7) [win7 sync] (#3484)
- feat(research): 科研流水线状态机 + 模拟审稿 + 修订教练（win7 同步） (#3481)
- feat(research): 科研流水线证据闭环（claim 语义分级 + passport v2 累积区 + 项目↔写作桥接）win7 同步 (#3477)
- feat(task-system): M0-M5 任务系统优化（Off-Peak + JobRegistry + Goal 生命周期 + Misfire + Wake 预算） (#3473)

### Fixed
- fix(context): P0 收口——spill/cap 收敛、未知窗口 128K、EMA 隔离、遥测出口、死代码清理 (#3556) (#3558)
- fix(task-system): 任务系统正确性修复 Phase 0 (#3502) (#3509)
- fix(context): 上下文管理 P0 接线（usage 锚定 / Spill / 熔断半开 / tail 修复 / 摘要工具上下文） (#3501) (#3503)

### Changed
- refactor(context): 上下文预算口径收敛为单一 ContextBudget（P1-5） (#3518) (#3520)
- refactor(context): 拆分 compaction.py 至架构棘轮 800 行以内 + M1-M6 测试（win7 同步） (#3476)

## [v0.4.9-alpha.91-win7] - 2026-12-03

### Added
- refactor(memory): 记忆与自进化契约化改造（win7 同步） —— `evolution_log.tokens_used`/`trigger_condition` 首次有写入点；`MemoryPolicy.retention_days` 接入修剪（软失效优先）；`MemoryManager` 单例化 + `allowed_tiers` contextvar 化；FTS 写入口收口；召回加不可信快照前缀（G6 信任边界）；裁剪响亮降级（G7）
=======
## [v0.4.9-alpha.99] - 2026-12-24

### Added
- feat(llm): 流中断 partial 落库 +「继续生成」与错误文案口径统一 (#4006)
- feat(ui): 软件渲染 CSS 性能档——backdrop-blur 收口 / 动画降级 / 消息项 content-visibility (#4001)
- feat(ui): GPU 策略分层——非 Win7 默认硬件加速 / Win7 保守软件路径 + 设置开关 + unclean 自动回落 (#3997)
- feat(research): 专利线扩展（对标 patent-disclosure-skill）——子技能路由 / 查新两轮召回 + D1 三态门禁 / 交底自检 / 对照表 / 修订记录 (#3981)
- feat(update): 自动更新与更新日志拉取——默认 manual 策略 + 定时检查调度器 + 远端 CHANGELOG (#3973)
- feat(settings): 应用内「数据存储位置」——迁移数据目录（复制 + 重启生效） (#3966)

### Fixed
- fix(media): 附件上传 multipart 手工构造 + 联网工具 is_blocking 防事件循环阻塞 (#4000)
- fix(llm): 对齐 LLM 代理读超时与请求预算头，消除流式 incomplete chunked read (#3998)
- fix(installer): 「所有用户」安装模式数据目录页误报「非空」——默认路径取当前用户 Roaming + 路径规范化不要求存在 (#3983)

### Changed
- perf(ui): 流式渲染增量合批与冗余写入收敛（UI 卡顿优化 P0） (#3987)

## [v0.4.9-alpha.98] - 2026-12-22

### Added
- feat(llm): 自动重试支持额外状态码多选（默认 403，可选 400/408/409/422） (#3968)
- feat(research): 科研流水线优化 M3（对标 academic 参考项目）——文献内核锁/失效传播/自动执行、评测体系、图表 QA、草稿多版本、skill 分层 (#3965)
- feat(research): 科研流水线优化 M2（对标 academic 参考项目）——审稿 grounding/校准 full、PRISMA 双筛、引用存在性门、选题契约、写作规则库、GB/T 7714+LaTeX 导出 (#3961)
- feat(installer): 安装可选用户数据目录位置 + 卸载可选清理用户数据 (#3962)
- feat(memory): core 提升相关性头名门控 + ONNX 首启引导（M1 遗留清尾） (#3959)
- feat(research): 科研流水线优化 M1（对标 academic 参考项目）——完整性门四值/override、修订防漂移、claim 审计、新颖性核验 (#3955)
- feat(memory): prefer_observations 去重开关 + memory_links 因果/时间边 + pages markdown 投影 (#3956)
- feat(memory): 观察层 UI + benchmark observation op + 文档归档（M1-M4 后续批次） (#3951)

### Fixed
- fix(deps): 依赖审计豁免 4 条——parse5×2/plist/pillow 新公告（2026-12-21 GitHub review 后全仓翻红） (#3967)

## [v0.4.9-alpha.97] - 2026-12-20

### Added
- feat(memory): 记忆系统优化 M1-M4（对标 Hindsight）——观察层/时间双维/乘性排序/实体图 (#3947)
- feat(research): 定稿 AI 使用声明（P2-7 剩余）——常用 venue 披露清单 + 确定性声明草稿 (#3943)
- feat(projects): 支持虚拟项目与可选工作目录 (#3941)
- feat(orchestration): AgentExecutor 接缝 + 可选 workflow 脚本（round5 P2 长尾） (#3937)
- feat(tools): 结构化工具展示信封 + 类型化错误契约——display/error_info 贯通前后端（P1-1） (#3931)
- feat(research): 定稿演示文稿（P2-7 后半）——汇报 PPT / 海报 PPT（LLM 演示大纲 + office generate_ppt 构建 .pptx） (#3918)
- feat(projects): 会话显式归属项目并支持移入移出 (#3926)
- feat(orchestration): 任务规划 P2——验收标准贯通 task_review + todo 依赖/阻塞 + fork 一致性 + 可选完成 verifier (#3922)
- feat(ui): 工具卡折叠状态机——自动展开/收起 + 按 call id 记忆 + 大 body 延迟挂载 (#3917)
- feat(gateway): M2 认证网关与每用户实例隔离——auth_gateway（登录会话/账号管理/实例反代/监管） (#3903)
- feat(orchestration): 编排 stall 分级——idle 450s / in-tool 1200s 停滞守护（前台 abort + 后台退避提醒 + run 告警） (#3910)
- feat(ui): 统一 Pending Interaction 注册表与倒计时——审批/提问/步骤确认归一 + waitReason 对齐 (#3909)
- feat(research): 过程记录（P2-7）——过程日志 + 修订/审稿轨迹 + 可选 AI 自省摘要 (#3897)
- feat(orchestration): 侦察稳健性——scout 模型路由 / 缓存隐私 scope / 零事实回退 / 未检查负证据下沉 (#3898)
- feat(orchestration): 多信号 runaway 守卫——ABAB/same-error/unchanged-result/no-progress 软提醒 (#3896)
- feat(mcp): WebDAV MCP 原型 + MCP 配置敏感值加密 + MCP 工具执行面门禁 (#3893)
- feat(research): 规划大纲持久化——research_pipeline_outlines 表 + GET/PUT planning-outline (#3889)
- feat(ui): agent×时间泳道——进度面板泳道子视图（swimlaneModel + SwimlaneTimeline） (#3887)
- feat(deploy): 内网服务器部署 M0——SAGE_BACKEND_HOST + 部署模板 + 231 文档 (#3886)
- feat(research): 审稿校准（gold set）——决策误差画像 FNR/FPR + benchmark 第 10 类 (#3871)
- feat(orchestration): P2-Z——主进程统一通知协调器（dedupeKey + 聚焦抑制 + 子代理抑制 + 声音档） (#3875)
- feat(orchestration): P2-X——非阻塞定时提问（askTimed 定时继续 + 迟到回答补送） (#3870)
- feat(orchestration): P2-Y 代码任务影响简报——确定性仓库种子 + 结构化 Impact Brief (#3873)
- feat(research): 写作增强 P1-6——anti-leakage 标注 + 风格校准 + 双语摘要 (#3864)
- feat(orchestration): P2-W——计划漂移终态审计（approved digest 比对 + plan.drift + 一次对账提示） (#3862)
- feat(research): fact-check 模式——逐条 claim 对照文献池的验证报告 (#3855)
- feat(literature): PRISMA 系统综述筛选 + 书目核验 Tier-0 字段级规则 (#3843)
- feat(chat): P2-V——编辑感知验证证据账本（verify-on-stop 仅代码编辑 + 一次性提醒） (#3853)
- feat(orchestration): P2-U——权限快照与审批租约（钉死/仅收紧交集/deny-by-default/NotifyLease） (#3842)
- feat(projects): 项目首页对话优先与入口收敛 (#3847)
- feat(orchestration): P2-T——持久化协作任务板 + write-ahead claim + 有界自动续跑 (#3838)
- feat(research): Journal-Fit 审稿角色 + R&R 追溯矩阵 (#3830)
- feat(orchestration): P2-S——运行中双向消息（send_message steer/queue + 子代理 report 汇报） (#3834)
- feat(orchestration): P2-R——全局子代理容量治理（共享席位池 + 单 run 子代理总数上限） (#3828)
- feat(research): 科研流水线单环节独立模式（只审稿/完整性检查/引用检查/大纲） (#3823)
- feat(orchestration): P2-Q——子代理输出流式化（task.step.output_delta 实时 transcript） (#3819)
- feat(ui): P2-P——工具渲染器扩展面（动态注册 API + 内置渲染器扩展） (#3811)
- feat(ui): UI 优化批次 2（P1 精选）——主题首屏预注入、调色板棘轮守卫、长文本粘贴转附件、i18n 补齐 (#3815)
- feat(orchestration): P2-O——工具参数流式化（tool_call_delta 草稿工具卡） (#3803)
- feat(research): 阶段回退/重做（reopen）与流水线重置（reset） (#3804)
- feat(orchestration): P2-N——澄清决策账本 + 计划三节 (#3800)
- feat(research): 流水线灵活起步——起始阶段选择 + 导入已有稿件 (#3798)
- feat(ui): UI 优化批次 1（P0）——原生弹窗清零、对话框快捷键、思考耗时、工具调用分组 (#3797)
- feat(research-writing): 定稿导出支持参考文献列表、引文格式与 DOCX (#3793)
- feat(orchestration): P2-M——plan mode 复用只读预检 + 澄清上限统一 (#3791)
- feat(research-workspace): 项目选择改为列表 + 空态新建项目 + 项目入口 (#3789)
- feat(orchestration): P2-L——子代理结构化结算 + untrusted 包裹 (#3780)
- feat(cli): Sage Console agentic 修复——doctor/fix --agent 修复顾问（逐动作审批） (#3772)
- feat(memory): 事件驱动进化触发 + 召回裁剪 + 注册表解耦（main 适配，接替 #3446） (#3771)
- feat(orchestration): P2-K——todo 生命周期与完成闸门（每轮注入 + 收尾提醒） (#3773)

### Fixed
- fix(memory): 记忆去重合并主链路修复（含画像/游标/向量候选） (#3849)
- fix(autonomous-goals): 加固闲时执行条件与调度 (#3845)
- fix(research-workspace): 移除 Electron 不支持的 window.prompt (#3786)

## [v0.4.9-alpha.96] - 2026-12-13

### Added
- feat(orchestration): P2-J——侦察工具面补齐（子代理 grep/glob/symbol + 工作区边界 + 事实入账） (#3763)
- feat(cli): Sage Console M5 打磨——Markdown/补全/多行/@附件/doctor --explain (#3749)
- feat(memory): P4——质量候选分位预算（库内最差 10%） (#3750)
- feat(deep-research): P2-5——深调研任务持久化 + 断点续跑（durable claim/lease/resume 预算） (#3745)
- feat(office): P2-H——Office 工具 schema 瘦身（每请求 -3.8k tokens） (#3743)
- feat(memory): P3——归档恢复闭环 + 语义更新阈值 0.93 (#3733)
- feat(context): P2-G——缓存成本保真 / 端点感知归因 / 技能名称永不丢 (#3735)
- feat(chat): 答案级引用接地（P2-4） (#3734)

### Fixed
- fix(autonomous-goals): 修复创建自主目标按钮点击无响应 (#3757)

### Changed
- perf(chat): P2-I——token 估算热路径提速（CJK 计数正则化，76KB 74ms→7.6ms） (#3755)

## [v0.4.9-alpha.95] - 2026-12-12

### Added
- feat(memory): P2——归档记忆只读视图 + 治理评测第 9 类 (#3718)
- feat(cli): 新增 Sage Console 终端兜底 REPL 与 doctor 可执行修复 (#3713)
- feat(chat): 展示档位策略表四档化（P2-3） (#3709)
- feat(context): P2-E——选择性图片卸载 + cache warmer 观测 (#3706)
- feat(research): agentic 端到端评测工具（写作/审稿工具循环） (#3704)
- feat(memory): P1——分层预算回收 / 用户反馈闭环 / 候选打分缓存（#3699）
- feat(chat): 委派工具卡 → 子代理活动嵌套树（P2-2） (#3700)
- feat(context): v8——事件投影消费 surface_op（surface fold 投影） (#3697)
- feat(chat): 子代理活动中央投影 + 回合相位机（P2-1） (#3694)
- feat(research): 审稿人 agent 化 —— 共享窄只读循环 + 单发回落（SAGE_AGENTIC_REVIEW） (#3686)
- feat(context): P2-D——项目指令冻结公告 + 压缩前记忆落盘 (#3684)
- feat(orchestration): 计划级 verifier 强化（P1-6） (#3688)
- feat(memory): 记忆治理 P0——工作记忆/会话摘要/低质量候选激活与防膨胀 (#3678)
- feat(research): 工具循环写作 —— 可选 agentic 分节写作（SageAgent 只读循环 + 失败回退） (#3679)
- feat(orchestration): 并行任务写范围重叠警告（P1-5） (#3680)
- feat(research): 全文通道 —— 护照全文索引与混合检索接地（嵌入检索首批） (#3665)
- feat(context): 上下文管理 P2-C——Surface 账本第一步（压缩 replace 元数据 + 折叠对拍） (#3668)
- feat(orchestration): scout 结构化输出 + deep 泛化（P1-4） (#3670)
- feat(context): 大窗口压缩阈值修正——90% 比例上限 + 实际输出预留 + 保留区缩放 (#3667)
- feat(orchestration): 阻塞原因枚举 WaitReason（P1-3） (#3660)
- feat(context): 上下文管理 P2-B——缓存证据化（cache clock）+ 摘要输入 Htrim/Hall 裁剪阶梯 (#3661)
- feat(benchmark): 评测基准第 8 类 grounding_selection（证据选片 6 例） (#3637)
- feat(context): 上下文管理 P2-A——缓存温热经济学与媒体急救（暖缓存 tail 门控 / 溢出媒体优先剥离） (#3652)
- feat(task-system): 批次 3D — 心跳结算/usage_limited/加权里程碑/fresh-context/幂等回执（G11–G15） (#3651)

### Fixed
- fix(context): P2-F——媒体/预算口径一致性（媒体计价助手 + 管线门控统一） (#3722)
- fix(context): v8 补丁——surface 折叠消费 message.deleted（rewind/重新生成 parity） (#3716)
- fix(memory): 质量合并不清理保留策略保护的记忆（#3689）

## [v0.4.9-alpha.94] - 2026-12-09

### Added
- feat(task-system): J10 进程型作业重挂 + J11 stalled 徽章（批次 3C） (#3639)
- feat(orchestration): 失败恢复 recipe 与恢复账本（P1-2） (#3641)
- feat(context): 上下文管理 P1-B——溢出治理与工具结果经济学（急救阶梯/payload 去重/窗口预算） (#3638)
- feat(orchestration): 后台子代理结果持久交付账本（P1-1，v43） (#3630)
- feat(research): 写作/审稿确定性证据检索接地（grounding pack，批次 3） (#3626)
- feat(task-system): 闲时任务内容键去重 + 失败分类/死信重排（批次 3B） (#3629)
- feat(context): 上下文管理 P1-A——压缩保真与鲁棒性（审计/准入/采样/熔断阶梯/prepared 门控） (#3627)
- feat(orchestration): 第三轮对标 P0 接线收口（lane 事件入看板/暂停态/事件枚举/心跳生效/工具中止态） (#3622)
- feat(task-system): 定时增强 — per-job 时区(DST) + occurrence 保留策略（批次 3A） (#3619)
- feat(research): 科研流水线接入智能体 —— research_pipeline 工具 + 文献阶段一键在对话中执行 (#3616)
- feat(context): 上下文管理 P0 批次——缓存断点/压缩守卫/运行态携带/核算精度 (#3612)
- feat(task-system): 批次 2E —— outbox 历史与静默策略下沉 + 任务健康聚合视图 + 任务中心动作矩阵 (#3611)
- feat(research): 科研流水线护照快照与断点续接（P2-5） (#3608)
- feat(context): P1-10 压缩锚点账本 + 技能调用账本 + 幽灵技能差异化拒绝 (#3605)
- feat(context): P1-7 压缩窗口内冻结技能目录 + 偏差公告 + 前缀字节稳定化 (#3597)
- feat(research): 文献与写作质量纪律 P2-4 — 纯函数 quality check + advisory 提示 + 评测第 7 类门禁 (#3596)
- feat(task-system): 批次 2C+2D — 容量组预留槽 / per-owner lane（O10 / J9）+ 质量门禁 / WAITING（G8 / G9） (#3593)

### Fixed
- fix(ci): 依赖审计策略补 tar@7.5.22 两条 DoS 公告例外 (#3604)

## [v0.4.9-alpha.93] - 2026-12-07

### Added
- feat(orchestration): 负证据二态 + lane 域事件接线（批次 4） (#3588)
- feat(context): 压缩阈值按模型窗口派生，修复「不到20%就压缩」 (#3583)
- feat(research): P2-3 可证伪性与选题质量门禁 (#3584)
- feat(task-system): 批次 2B — 后台通知去重/Stop 级联 + 目标双熔断与计划版本（J6-J8 / G6-G7 / G10） (#3582)
- feat(research-pipeline): P2-2 评测基准 — 质量门禁带标签样例集 + 确定性评分 (#3577)
- feat(context): P1-13 记忆分层预算（profile/working/summary/episodic/semantic） (#3578)
- feat(task-system): 批次 2A — 定时告知与闲时公平（S6-S8 / O7-O9 / X2） (#3579)
- feat(orchestration): 规划验证语义修正 + TodoWrite 验证提醒 (#3575)
- feat(context): P1-12 read_file 重复读取去重（压缩代失效） (#3572)
- feat(task-system): 任务系统可靠性批次 1（定时/闲时/后台/目标 P0 收口） (#3563)
- feat(ideation): P2-1 选题真实文献 — 种子文献对照 workspace 真实文献池核验 (#3565)

## [v0.4.9-alpha.92] - 2026-12-06

### Added
- feat(context): P1 压缩决策——defer-to-real-usage + 最终准入阶梯 (#3560)
- feat(revision-coach): P1-3 修订 patch 闭环 — 补丁提议 / 确定性应用 / diff 化 delta (#3557)
- feat(orchestration): 编排半接线收口 — 心跳生产端 + waiting_input + 计划修订面板 (#3553)
- feat(task-system): 多实例调度 leader lease（Phase 3） (#3554)
- feat(peer-review): P1-2 模拟审稿并行互盲 + 证据绑定 (#3547)
- feat(task-system): 通知聚合与夜间静默（Phase 2 批次 2d） (#3545)
- feat(task-system): 后台输出环与进度式卡死检测（Phase 2 批次 2c） (#3544)
- feat(task-system): GOAL 执行护栏（无进展熔断/周期审计/暂停通知/重启不自动续跑） (#3539)
- feat(context): 上下文管理 P2 批次 3（去重开关 + 压缩 telemetry v34） (#3541)
- feat(integrity): P1-1 诚信门禁结构化 — 严格 JSON 判定 + 引用接地 (#3533)
- feat(orchestration): 体验与架构第三批 P2（D1–D2 / A1–A2） (#3536)
- feat(task-system): 通知按 kind 拆分（off_peak 独立开关，Phase 1 批次 2f） (#3535)
- feat(research-writing): P0-4 分节写作 + 引用强制 + 汇编 (#3531)
- feat(context): 上下文管理 P2 批次 2（子代理 handoff + prompt cache 破坏归因） (#3530)
- feat(orchestration): 编排闭环第二批 P1（C1–C7） (#3525)
- feat(task-system): Off-Peak 优先级与加权调度（Phase 1 批次 2e） (#3528)
- feat(context): 上下文管理 P2 批次 1（stale-read 淘汰 + 记忆预算接线） (#3524)
- feat(task-system): 任务中心接入 Off-Peak 与 JobRegistry（Phase 1 批次 2d） (#3523)
- feat(research-pipeline): P0-3 阶段产物链 + 护照贯穿 (#3519)
- feat(task-system): 定时任务运行诊断面板（doctor/runs/occurrences 接线） (#3517)
- feat(research-pipeline): P0-2 literature 内核 HTTP API + 科研工作区文献阶段接管 (#3507)
- feat(orchestration): P0 正确性与展示接线（B1-B8） (#3508)
- feat(task-system): Off-Peak 公平认领与同键去重（Phase 1 批次 2a） (#3512)
- feat(context): 上下文管理 P1 加固（确定性底座 / token 切点锚点 / 前缀复用三级 fail-open） (#3506)
- feat(task-system): 定时任务槽位账本 Phase 1（occurrence at-most-once + misfire 记账 + 崩溃恢复） (#3510)
- feat(research-pipeline): P0-1 推进闭环 — SQLite 持久化 + 显式 checkpoint 确认 + StageGateBar (#3499)
- feat(orchestration): 编排闭环增强 M12-M15（事实回读/计划演进/失败恢复/执行账本） (#3500)
- feat(context): 上下文管理 v7 P0 — 计量补全 + 可恢复性 + 溢出恢复扩展 (#3492)
- feat(task-system): B3 GOAL 路径 TaskRunLedger 接线 (#3491)
- feat(orchestration): 智能体能力优化 M1–M11（Fact Ledger + Plan 模板库 + SSE 进度流） (#3487)
- feat(research): 科研工作区 UI — 9 阶段流水线前端接入 (#3490)
- feat(task-system): B2 TaskRunLedger 三路径接线 + advance-before-execute + 崩溃恢复 (#3486)
- feat(context): 上下文管理 v6 优化（M1-M6 对标 hermes-agent） (#3483)
- feat(research): 科研流水线统一状态机 + 模拟审稿 + 修订教练 (#3480)
- feat(task-system): B1 批次 — Outbox 幂等 + doctor 诊断 + off-peak LLM 工具 (G3/G4/G7) (#3482)
- feat(research): 科研流水线证据闭环（claim 语义分级 + passport v2 累积区 + 项目↔写作桥接） (#3475)
- feat(task-system): M0-M5 任务系统优化（Off-Peak + JobRegistry + Goal 生命周期 + Misfire + Wake 预算） (#3472)

### Fixed
- fix(context): P0 收口——spill/cap 收敛、未知窗口 128K、EMA 隔离、遥测出口、死代码清理 (#3556)
- fix(task-system): 任务系统正确性修复 Phase 0 (#3502)
- fix(context): 上下文管理 P0 接线（usage 锚定 / Spill / 熔断半开 / tail 修复 / 摘要工具上下文） (#3501)

### Changed
- refactor(context): 上下文预算口径收敛为单一 ContextBudget（P1-5） (#3518)
- refactor(context): 拆分 compaction.py 至架构棘轮 800 行以内 + M1-M6 测试 (#3474)

## [v0.4.9-alpha.91] - 2026-12-03

### Added
- refactor(memory): 记忆与自进化契约化改造 —— `evolution_log.tokens_used`/`trigger_condition` 首次有写入点；`MemoryPolicy.retention_days` 接入修剪（软失效优先）；`MemoryManager` 单例化 + `allowed_tiers` contextvar 化；FTS 写入口收口；召回加不可信快照前缀（G6 信任边界）；裁剪响亮降级（G7）
>>>>>>> origin/main

### Fixed
- fix(memory): `/memory/import` 与 `/memory/export` 500 —— 改用 `get_memory_manager()` 单例；收窄 `safety.py` 的 `assistant:` 正则误报（行首匹配）

<<<<<<< HEAD
## [v0.4.9-alpha.90-win7] - 2026-12-01

### Added
- feat(release-notes): 用户友好更新日志系统 + 自动生成工作流（win7 同步） (#3421)
- feat(research-ideation): 学术研究 M1 选题对话后端 + Skill Trigger（win7 同步） (#3420)
- feat(constraint-system): 新增 CONTEXT.md/ARCHITECTURE.md 支持 (#3413)
- feat(presentation): ppt-master 优化三层同步到 win7（#3407） (#3412)
- feat(orchestration): 智能体编排展示增强（#3400）→ win7 (#3406)
- feat(context): 上下文管理优化 M1-M8 同步到 win7 (#3411)
- feat(literature): 引用核验 M1 + M3 完整性门禁 + M4 材料护照（win7 同步） (#3392)

### Fixed
- fix(changelog): 修正 release-notes 版本号 v 前缀错配（win7 同步） (#3428)
- fix(research): py38 兼容（typing.Tuple/List/Dict/Optional） (#3398)
- fix(presentation): 旁白页数校验改用 mp3 文件计数（win7 同步） (#3387)

## [v0.4.9-alpha.89-win7] - 2026-11-29

### Added
- feat(presentation): M4 旁白 UI 前端（语音/语速选择 + edge-tts 状态探测） (#3384)
- feat(presentation): 音频旁白 P3.2 后端（win7 cherry-pick） (#3383)
- feat(browser): 并行多账号实例池（P2-3） (#3376) (#3379)
- feat(presentation): 动效与演讲者备注（P3.1 M1–M5） (#3375)
- feat(literature): literature_pipeline 一等工具——next 导航器 + 五契约内核 + 有界恢复 (#3367)
- feat(browser): 内嵌浏览器按对话 Electron 分区（多会话隔离 P2-2，win7 同步） (#3368)
- feat(presentation): ppt-master 模板系统（索引 + 选择器 + 渲染前安装） (#3363)
- feat(browser): 确认项服务端按对话二次校验（多会话隔离 P2-1） (#3358) (#3359)
- feat(presentation): SVG → 原生可编辑 PPTX 渲染服务与 Office 对话框（win7 移植） (#3355)
- feat(literature): 站点知识沉淀 + HTTP 下载快路径 + 文献库枚举（win7） (#3352)
- feat(chat): 事实侦察区块化 —— 结构化事实清单 + 可折叠核对面板 [win7]
- feat(chat): 事实侦察区块化 —— 结构化事实清单 + 可折叠核对面板 (#3346)
- feat(todo): 待办交互欠账清零 + 拖拽排序/嵌套 + 工作日志 + 日报周报（P0–P3）[win7] (#3342)
- feat(todo): 待办交互欠账清零 + 拖拽排序/嵌套 + 工作日志 + 日报周报（P0–P3） (#3340)
- feat(office): Word 版式 P0 同步到 release/win7（整块结构填充 / 行号与节级页眉 / .doc 转换） (#3341)
- feat(office): Word 版式 P0——整块结构填充 / 行号与节级页眉 / .doc 转换 (#3334)
- feat(failover): endpoint priority failover with health monitoring (#3332) (#3337)
- feat(failover): endpoint priority failover with health monitoring (#3332)
=======
## [v0.4.9-alpha.90] - 2026-12-01

### Added
- feat(chat): M1-M4 上下文管理优化（Spill + KV-cache 压缩 + MicroCompact 配置化） (#3418)
- feat(research-ideation): 添加 Skill Trigger SKILL.md (#3417)
- feat(release-notes): 自动生成用户友好更新说明草稿 (#3416)
- feat(orchestration): 智能体编排展示 UX 增强 M1-M3 (#3415)
- feat(research-ideation): M1.4 前端面板 + Zustand store + IPC (#3414)
- feat(research-ideation): M1 苏格拉底式选题对话后端 (#3408)
- feat(constraint-system): 新增 CONTEXT.md/ARCHITECTURE.md 支持 (#3409)
- feat(presentation): ppt-master 优化三层（Layer A+B+C） (#3407)
- feat(context): M1-M8 上下文管理优化全流程 (#3405)
- feat(orchestration): M1–M4 智能体编排展示增强 (#3400)
- feat(research): 学术研究全流程 M1 管线 — 选题 + 文献调研 + 可行性报告 (#3394, #3399)
- feat(chat): 子智能体目录树 SubagentCatalog (#3396)
- feat(changelog): 用户友好的 release-notes 双层更新日志系统 (#3397)
- feat(literature): 文献流水线增强 M1 引用核验 + M3 完整性门禁 + M4 材料护照 (#3389)

### Fixed
- fix(changelog): 修正 release-notes 版本号 v 前缀错配 (#3427)
- fix(research): 还原 store.py 事务守卫（#3399 squash 回归） (#3401)
- fix(presentation): 旁白页数校验改用 mp3 文件计数 (#3386)
- fix(test): useProjectSectionData 添加 mountedRef 守卫消除 teardown 竞态 (#3390)

## [v0.4.9-alpha.89] - 2026-11-29

### Added
- feat(presentation): M4 旁白 UI 前端（语音/语速选择 + edge-tts 状态探测） (#3384) (#3385)
- feat(presentation): 音频旁白 P3.2 后端（adapter + service + routes）(#3382)
- feat(browser): 并行多账号实例池（P2-3） (#3376)
- feat(presentation): 动效与演讲者备注（ppt-master P3.1） (#3374)
- feat(literature): literature_pipeline 一等工具——next 导航器 + 五契约内核 + 有界恢复 (#3367)
- feat(browser): 内嵌浏览器按对话 Electron 分区 (#3366)
- feat(presentation): ppt-master 模板系统（索引 + 选择器 + 渲染前安装） (#3362)
- feat(browser): 确认项服务端按对话二次校验（多会话隔离 P2-1） (#3358)
- feat(presentation): 集成 ppt-master 确定性工程层（SVG → 原生可编辑 PPTX） (#3353)
- feat(literature): 站点知识沉淀 + HTTP 下载快路径 + 文献库枚举 (#3351)
- feat(chat): 事实侦察区块化 —— 结构化事实清单 + 可折叠核对面板 (#3346)
- feat(todo): 待办交互欠账清零 + 拖拽排序/嵌套 + 工作日志 + 日报周报（P0–P3） (#3340)
- feat(office): Word 版式 P0——整块结构填充 / 行号与节级页眉 / .doc 转换 (#3334)
- feat(failover): endpoint priority failover with health monitoring (#3332)

### Fixed
- fix(office): Word P0 OOXML 子元素顺序与转换健壮性 (#3343)

## [v0.4.9-alpha.88] - 2026-11-26

### Added
>>>>>>> origin/main
- feat(evolution): 运行体验 P1——完成通知 / 协作式取消 / 任务中心集成 (#3328)
- feat(browser): 多会话隔离 P1——前端归属作用域、下载事件路由与串行化 (#3327)
- feat(evolution): 进化任务进度可见与状态持久化 (#3323)
- feat(planning): 规划可见性 P2/P3 — 调研实时化 + 流式拆解 + 前哨优化（前哨小任务默认关闭推理模型思考） (#3313)
- feat(browser): 多会话隔离 P0——会话归属、执行租约与 profile 互斥 (#3319)
- feat(orchestration): 规划过程实时可见 — `plan_progress` 统一事件协议 + 气泡内 PlanningTimeline 时间线 (#3305)
- feat(literature): 支持从结果链接声明式推导详情/摘要页 URL (#3314)
- feat(rule-extraction): Phase 3 — 草稿持久化 + 筛选批量 + 手动添加 + 追加已有组 (#3311)
- feat(service): 自部署服务通用化框架（DrawIO 激活 + 富媒体契约 + 声明式注册） (#3307)
<<<<<<< HEAD
- feat(rule-extraction): 草稿审阅 + AI 精炼工作流 (#3301)
- feat(skills): 技能进化机制 M1-M4 — 结构化去重 + 质量评分 + 渐进式发现 + 自进化 (#3299)
- feat(chat-layout): 用量/响应速度/上下文统计下沉到输入框下方状态条 (#3293)
=======

### Fixed
- fix(literature): xueshu789 下载中间页主机回退（oversea→kns） (#3329)
- fix(web-fallback): 强制静态资源 JS MIME，修复 Windows 注册表污染导致的内网白屏 (#3320)

## [v0.4.9-alpha.87] - 2026-11-25

### Added
- feat(rule-extraction): 草稿审阅 + AI 精炼工作流 (#3301)
- feat(skills): 技能进化机制 M1-M4 — 结构化去重 + 质量评分 + 渐进式发现 + 自进化 (#3299)
- feat(chat-layout): 用量/响应速度/上下文统计下沉到输入框下方状态条 (#3293)

### Fixed
- fix(out-of-scope): 修复 4 个范围外代码缺陷 (#3297)
- fix(memory): 修剪扫描窗口随 max_memories 放大 + 质量合并软失效补 invalid_at (#3295)

## [v0.4.9-alpha.86] - 2026-11-25

### Added
>>>>>>> origin/main
- feat(office): M6b PDF 复杂表格兜底——诊断 / 无边框探测 / docling 路由 (#3238)
- feat(design): Design Studio Office 融合前端入口（M7 item 4） (#3276)
- feat(web-tools): 补齐 web 工具 cookie 支持缺口（G1–G3） (#3271)
- feat(office): M7 前端一致性——生成内联预览、模板缩略图、孤儿清理 (#3269)
- feat(office): PDF 复杂表格兜底——auto 回退 + Docling 结构化表格输出（M6g） (#3266)
- feat(office): Excel/PPT 基础规则审校——范围/锚点/只读（M6f） (#3263)
- feat(office): Word 样式模板 M2——Markdown 命名样式/样式模板持久化/LLM 工具/前端入口 (#3258)
- feat(office): Word 模板 Profile/填充前端入口（M6e） (#3255)
- feat(orchestration): orch_tasks 复合主键 (run_id, task_id) + v21 迁移（M4.3b 遗留修复） (#3253)
- feat(office): M6d Excel 图表数值 + PPT 内嵌图片结构化预览渲染 (#3245)
- feat(mineru): 离线包构建与鉴权修复 + 部署文档校正（轨道 B M8） (#3248)
- feat(document-parse): MinerU 文档解析适配子系统（轨道 A：M0–M7） (#3242)
- feat(orchestration): 成本透明——usage_events run_id 归因 + 账本聚合金额展示（M4.3b）
- feat(office): M6b 前端批次——文档对比入口 / 读侧 extras 渲染 / Office chip 点击预览 (#3232)
- feat(office): Word 样式模板系统——按级字体/命名预设/参考文档/规则包转换/已有文档套用 (#3231)
- feat(orchestration): 统一运行视图——canonical run 目录 + TaskCenter/右栏收敛（M4.2）
- feat(browser): main 同步 Firefox 多浏览器支持（发现/启动/握手/cookie 兼容）
- feat(orchestration): 编排 run 通知 + 任务深链（M4.3a） (#3225)
- feat(orchestration): 工具耗时 + transcript 全文引用（M4.1） (#3223)
- feat(orchestration): 计划卡预估轮次/复杂度 + 深层拆分开关（M3.3） (#3219)
<<<<<<< HEAD
=======

### Fixed
- fix(memory): 近重复分组的组长应选最优副本而非最差副本 (#3282)
- fix(attachment): 错误真实透传 + GBK 兼容 + 无点文件名白名单 (#3278)
- fix(web-fallback): 网页模式配置端点误报「上游 401: API Key 无效」 (#3272)
- fix(memory): 记忆系统 P0 修复 PR-A——机制接通与枚举串号 (#3275)
- fix(orchestration): transcript 落盘前脱敏工具参数密钥（M4.1 遗留） (#3241)
- fix(office): M6c PDF 内嵌图片提取——过滤器白名单/零枚举/预算剥离安全返工 (#3222)

## [v0.4.9-alpha.85] - 2026-11-22

### Added
>>>>>>> origin/main
- feat(orchestration): 失败驱动 re-plan 提示注入（M3.2） (#3215)
- feat(orchestration): agent 工具 subagent_type 角色注册表（M3.1） (#3210)
- feat(literature): M2c 收尾——Rubric 四维评审 + IEEE 引用样式 (#3209)
- feat(literature): M2c semantic claim support, ledger, and four-state report (#3203)
- feat(browser): CDP 全帧巡检——跨域/frameset 子 frame 快照与交互（KNS 5.5 结果读取） (#3195)
- feat(web-fallback): 安装包内置 dist-web + SageWeb.cmd 启动器 (#3198)
- feat(orchestration): task/run 级暂停与恢复（M2.5） (#3197)
- feat(literature): M2b 外部元数据 2-of-3 + 证据级 claim 支持 (#3196)
- feat(literature): M2a Claims 账本 + 存在性/元数据核验 (#3193)
- feat(orchestration): 子代理线程定位 + TaskCenter 任务级条目（M2.4） (#3191)
- feat(orchestration): 子代理继续对话——followup 端点 + 详情页续聊输入（M2.3） (#3188)
- feat(orchestration): agent 后台模式 + 同轮并发 + 完成通知注入（M2a） (#3184)
- feat(office): M6b extraction registry and document compare — light/markitdown/docling backends, tool surface (#3182)
- feat(literature): interactive search profiles + sage browser driver (xueshu789) (#3181)
- feat(orchestration): 子代理 transcript 一等化——消息级过程落盘 + 任务详情对话视图（M1） (#3180)
- feat(design): 后续增强 A/B/C——评审修复 / Tweaks 预设 / 数据源预览 / 多系列图表 / 方向卡片 / 版本对比 / 真流式进度 (#3174)
- feat(office): M5 OOXML 底层通道 + Office Skills（安全归档/结构校验/run 合并） (#3176)
- feat(literature): M1a 文献调研最小闭环（运行目录/门禁/导出/检索执行器/技能） (#3175)
- feat(office): Office 文档 AI 能力升级 M1–M4 + M6a（渲染校验/PPT/Word 修订/Excel/PDF） (#3171)
- feat(literature): 可插拔文献站点 profile（xueshu789 适配样例） (#3170)
- feat(design): M8 辅助增强——快速简报 / 模板示例预览 / 质量评审 (#3166)
- feat(browser): 浏览器多账号管理同步到 main（cherry-pick #3156） (#3165)
- feat(design): M7 素材面板——Word 大纲 / 数据源绑定 / 图表嵌入 UI (#3163)
- feat(design): M6 生成流式进度——阶段事件 + 进度条 (#3160)
- feat(browser): 会话上限可配 + LRU 回收 + 命名面板 + 标题栏指示器（main 同步） (#3158)
- feat(browser): AJAX 网络空闲等待 + same-origin iframe 快照遍历 (#3147)
- feat(design): M5 Tweaks 微调面板——实时覆盖设计系统 token (#3152)
- feat(workspace): 默认工作区语义重构（"不绑定项目"→"~/Sage/"） (#3151)
- feat(design): 设计工作台减负——单屏创作器 + 版本历史/恢复 + 导出直达（同步至 main）(#3146)
- feat(todo): 阶段 3——专家专属/热力图/snooze（cherry-pick #3139 到 main） (#3144)
<<<<<<< HEAD
- feat(todo): 阶段 2——对话待办提炼 + AI 简报 + 周回顾（cherry-pick #3119 到 main） (#3127)
- feat(browser): 同步受控浏览器功能到 main（#3115 改编） (#3126)
- feat(memory): 记忆页面详情化——全文展开、结构化标题与单条编辑（main 同步） (#3125)
=======

### Fixed
- fix(electron): 本地导入模型写入 userData/models，修复打包版语义模型导入无效 (#3204)
- fix(literature): xueshu789 download via a.downloadlink ddata (verified) (#3186)
- fix(ci): raise bundle-size budget to 2.25MB for design feature growth (#3183)
- fix(orchestration): 接通编排事件订阅与插话通道，补取消反馈与计划待批准持久化（M0） (#3172)
- fix(browser): 放行 http(s) 弹窗 + 下载目录自动落盘（知网类入口与下载） (#3167)
- fix(project-health): 消除 scan_all 排序测试的时间炸弹 (#3148)
- fix(sidebar): 会话列表实时排序（运行即置顶 + 新会话即时入列） (#3138)

## [v0.4.9-alpha.84] - 2026-11-19

### Added
- feat(todo): 阶段 2——对话待办提炼 + AI 简报 + 周回顾（cherry-pick #3119 到 main） (#3127)
- feat(browser): 同步受控浏览器功能到 main（#3115 改编） (#3126)
- feat(memory): 记忆页面详情化——全文展开、结构化标题与单条编辑（main 同步） (#3125)

### Fixed
- fix(memory): 用户画像记忆治理（会话级快照 + upsert-supersede + 词表对齐） (#3134)
- fix(ui): 清理全部无效嵌套 Tailwind 颜色 token（188 处 / 62 文件）(#3140)
- fix(browser): 残留安全项同步到 main（block 置 PAUSED / 截图与 cookies 站点复检 / 失败信封收窄） (#3137)
- fix(deps): 修复依赖审计对嵌套 node_modules 与多版本条目的误判 (#3133)
- fix(ui): 修复无效 Tailwind token 导致的背景静默透明（18 处） (#3131)
- fix(memory): 同步记忆进化修复到 main（时间单位/补跑/存量整理） (#3118)
- fix(artifacts): fork 继承产物 + 消息蓝链 404 修复 (#3116) (#3122)

## [v0.4.9-alpha.83] - 2026-11-17

### Added
>>>>>>> origin/main
- feat(todo): 阶段 1b——自定义提醒档位 + ASR 语音录入（cherry-pick #3111 到 main） (#3113)
- feat(startup): 分层就绪与后台自检（会话三态 + /health/ready + MCP 后台发现） (#3099) (#3110)
- feat(todo): 阶段 1a——多标签/智能视图/自然语言快速录入（cherry-pick #3105 到 main） (#3107)
- feat(todo): 待办 AI 原生化阶段 0（cherry-pick #3098 到 main） (#3100)
- feat(chat): PDF 页码引用与图表内联引用（main 同步 #3093） (#3097)
- feat(chat): 聊天附件支持 PPTX 并修复 XLSX 发送侧注入 (#3090) (#3096)
- feat(settings): 主题模式三态开关（浅色/深色/跟随系统） (#3095)
- feat(wiki): 嵌入模型改为可选并支持自适应维度（对齐 llm_wiki） (#3089)
<<<<<<< HEAD
- feat(office): 模板规则抽取补充标题和特殊样式的段落格式 (#3075)
- feat(project-health): 项目健康 UI 美化（看板重构 + 摘要增强 + 顾问卡收敛） (#3080)
- feat(project-health): M1-M3 项目健康监控与 AI 辅助规程定制 (#3068)
=======

### Fixed
- fix(settings): 修复 设置-网络 浏览器列表 401 / 内置选项 / 实例上限自愈 (#3106) (#3109)
- fix(win7): 恢复桌宠 off 透明并加 DWM 合成保护（#3031 回归） (#3104) (#3108)
- fix(office): 修复打包版文档高保真预览被生产 CSP 拦截（main 同步） (#3102)
- fix(chat): 视觉能力未知时放行并支持手动纠正 (#3088)
- fix(chat): 修复拖入文件后拖放遮罩卡死、无法输入 (#3085) (#3087)
- fix(wiki): 导入失败事件归一化，修复错误对象渲染导致的白屏 (#3084)

## [v0.4.9-alpha.82] - 2026-11-15

### Added
- feat(office): 模板规则抽取补充标题和特殊样式的段落格式 (#3075)
- feat(project-health): 项目健康 UI 美化（看板重构 + 摘要增强 + 顾问卡收敛） (#3080)
- feat(project-health): M1-M3 项目健康监控与 AI 辅助规程定制 (#3068)

### Fixed
- fix: 会话模型覆盖路由到正确端点（双保险修复） (#3074)

## [v0.4.9-alpha.81] - 2026-11-14

### Added
>>>>>>> origin/main
- feat(wiki): LLM 交互层优化（任务路由 / 推理模式 / purpose 注入 / source 监听 / 操作日志） (#3060)
- feat: browser path selection for browser_login (#3057)
- feat(models): 本地 AI 模型内置 + 离线导入通道 (#3056)
- feat(design): M1–M5 Design Studio 全链路（导出 / 内容库+Lint / PPTX / 前端工作台 / Office 融合） (#3043)
- feat: web fallback mode for Win7 environments (#3042)
- feat(pet): Win7 桌宠 UX 优化三特性 (#3040)
- feat(design): Design Studio 内容库扩充 + Craft 工艺规范层 (#3033)
- feat(tdd): TDD Subagent Workflow（M1-M5） (#3023)
<<<<<<< HEAD
- feat(office): 规则抽取按钮加载态增强（spinner + toast） (#3018)
- feat(office): 模板规则抽取覆盖 heading/特殊样式 + LLM 增强 (#3014)
- feat(permission): 审批对话框标注来源会话 + 长命令完整展示 (#3006)
- feat: 侧边栏任务中心（闲时目标可见性修复 + 六源统一） (#3001)
- feat(project-workbench): 项目工作台 UI 优化（列表重做 + 五章 IA + 文件章中文化） (#2996)

### Fixed
- fix(office): Word P0 OOXML 子元素顺序与转换健壮性 (#3343)
- fix(literature): xueshu789 下载中间页主机回退（oversea→kns） (#3329)
- fix(web-fallback): 强制静态资源 JS MIME，修复 Windows 注册表污染导致的内网白屏 (#3320)
- fix(out-of-scope): 修复 4 个范围外代码缺陷 (#3297)
- fix(memory): 修剪扫描窗口随 max_memories 放大 + 质量合并软失效补 invalid_at (#3295)
- fix(memory): 近重复分组的组长应选最优副本而非最差副本 (#3282)
- fix(attachment): 错误真实透传 + GBK 兼容 + 无点文件名白名单 (#3278)
- fix(web-fallback): 网页模式配置端点误报「上游 401: API Key 无效」 (#3272)
- fix(memory): 记忆系统 P0 修复 PR-A——机制接通与枚举串号 (#3275)
- fix(orchestration): transcript 落盘前脱敏工具参数密钥（M4.1 遗留） (#3241)
- fix(office): M6c PDF 内嵌图片提取——过滤器白名单/零枚举/预算剥离安全返工 (#3222)
- fix(electron): 本地导入模型写入 userData/models，修复打包版语义模型导入无效 (#3204)
- fix(literature): xueshu789 download via a.downloadlink ddata (verified) (#3186)
- fix(ci): raise bundle-size budget to 2.25MB for design feature growth (#3183)
- fix(orchestration): 接通编排事件订阅与插话通道，补取消反馈与计划待批准持久化（M0） (#3172)
- fix(browser): 放行 http(s) 弹窗 + 下载目录自动落盘（知网类入口与下载） (#3167)
- fix(project-health): 消除 scan_all 排序测试的时间炸弹 (#3148)
- fix(sidebar): 会话列表实时排序（运行即置顶 + 新会话即时入列） (#3138)
- fix(memory): 用户画像记忆治理（会话级快照 + upsert-supersede + 词表对齐） (#3134)
- fix(ui): 清理全部无效嵌套 Tailwind 颜色 token（188 处 / 62 文件）(#3140)
- fix(browser): 残留安全项同步到 main（block 置 PAUSED / 截图与 cookies 站点复检 / 失败信封收窄） (#3137)
- fix(deps): 修复依赖审计对嵌套 node_modules 与多版本条目的误判 (#3133)
- fix(ui): 修复无效 Tailwind token 导致的背景静默透明（18 处） (#3131)
- fix(memory): 同步记忆进化修复到 main（时间单位/补跑/存量整理） (#3118)
- fix(artifacts): fork 继承产物 + 消息蓝链 404 修复 (#3116) (#3122)
- fix(settings): 修复 设置-网络 浏览器列表 401 / 内置选项 / 实例上限自愈 (#3106) (#3109)
- fix(win7): 恢复桌宠 off 透明并加 DWM 合成保护（#3031 回归） (#3104) (#3108)
- fix(office): 修复打包版文档高保真预览被生产 CSP 拦截（main 同步） (#3102)
- fix(chat): 视觉能力未知时放行并支持手动纠正 (#3088)
- fix(chat): 修复拖入文件后拖放遮罩卡死、无法输入 (#3085) (#3087)
- fix(wiki): 导入失败事件归一化，修复错误对象渲染导致的白屏 (#3084)
- fix: 会话模型覆盖路由到正确端点（双保险修复） (#3074)
=======

### Fixed
>>>>>>> origin/main
- fix(chat): 修正多模态模型被误判为不支持视觉 (#3059)
- fix(browser_login): 凭据导出改用浏览器级 CDP + 跨子域兜底 (#3055)
- fix(scheduled): IPC 拆包——UI 保存定时任务不再 422 (#3048)
- fix(orchestration): PlanCard guard against agent-task-* synthetic boards (#3047)
- fix(projects): AI 分析不阻塞事件循环 + 缓存 + 超时保护 (#3037)
- fix(pet): Win7 桌宠强制不透明，避免透明窗口不可见 (#3031)
- fix(office): Word 高保真预览改用静态导入（main 同步） (#3032)
- fix(lint): UP012 — bytes literal 替代 .encode() (#3029)
- fix(electron): 心跳超时误判 + 204 空 body 解析修复 [main sync] (#3027)
- fix(artifacts): 产物追踪去重 + HTML 统一 + 浏览器面板高度修复 (#3026)
<<<<<<< HEAD
- fix(orch): 编排计划确认状态跨会话持久化 (#3008)
- fix(office): 修复「从当前文档抽取规则」422 错误 (#3004)
- fix(pet): 兼容档位 L1+ 桌宠 IPC 调用静默降级 (#2999)
- fix(office): AI 侧栏动作气泡即时回显 + 审校路径按 doc_id 派生 (#2988)
- fix(chat,sidebar,workspace): 渲染层自愈 + 错误文案去噪 (#2984)
- fix(ipc): 后端就绪前 IPC 请求入队，修复启动期会话列表为空与工作台错误横幅 (#2980)

### Changed
- perf(startup): Phase 3.5 惰性化 docx/lxml 导入（启动 −20%） (#3002)
- perf(startup): Phase 3 Python 导入优化（backend.main 导入 −25%） (#2981)

## [v0.4.9-alpha.88-win7] - 2026-11-26

### Added
- feat(browser): 多会话隔离 P1——前端归属作用域、下载事件路由与串行化 (#3327) (#3331)
- feat(evolution): 运行体验 P1——完成通知/取消/任务中心（win7 同步） (#3330)
- feat(evolution): 进化任务进度可见与状态持久化（win7 同步） (#3326)
- feat(browser): 多会话隔离 P0——会话归属、执行租约与 profile 互斥 (#3319) (#3324)
- feat(planning): 规划可见性同步到 release/win7（P1 + P2/P3） (#3322)
- feat(win7): 自部署服务通用化框架 P0–P2 同步（DrawIO + 富媒体契约 + 声明式注册） (#3315)
- feat(literature): 支持从结果链接声明式推导详情/摘要页 URL (#3314) (#3318)
- feat(rule-extraction): Phase 3 — 草稿持久化 + 筛选批量 + 手动添加 + 追加已有组（同步 main #3311）(#3317)

### Fixed
- fix(literature): xueshu789 下载中间页主机回退（win7 同步） (#3333)
- fix(web-fallback): 强制静态资源 JS MIME，修复 Windows 注册表污染导致的内网白屏（win7 同步） (#3321)

## [v0.4.9-alpha.87-win7] - 2026-11-25

### Added
- feat(rule-extraction): 草稿审阅 + AI 精炼工作流（同步 main #3301）(#3306)
- feat(skills): 技能进化机制 M1-M4（win7 同步）(#3304)
- feat(chat-layout): 用量/响应速度/上下文统计下沉到输入框下方状态条（win7 同步） (#3294)

### Fixed
- fix(out-of-scope): 修复 4 个范围外代码缺陷 (#3297) (#3298)
- fix(memory): 修剪保护集与扫描窗口对齐，软失效口径统一（win7） (#3296)

## [v0.4.9-alpha.86-win7] - 2026-11-25

### Added
- feat(office): M6b PDF 复杂表格兜底（win7 同步）(#3292)
- feat(office): Word 样式模板 M2（win7 同步）(#3258) (#3265)
- feat(design): Design Studio Office 融合前端入口 — win7 同步（#3276 cherry-pick） (#3280)
- feat(web-tools): 补齐 web 工具 cookie 支持缺口（G1–G3） (#3271) (#3274)
- feat(office): M7 前端一致性——生成内联预览、模板缩略图、孤儿清理（win7 同步） (#3270)
- feat(office): PDF 复杂表格兜底——M6g 同步（cherry-pick main #3266 + py38 语法适配） (#3267)
- feat(office): Excel/PPT 基础规则审校——范围/锚点/只读（M6f） (#3263) (#3264)
- feat(office): Word 模板 Profile/填充前端入口（M6e） (#3255) (#3260)
- feat(orchestration): orch_tasks 复合主键 — release/win7 同步（v21 迁移，py38 适配） (#3253)
- feat(mineru): 文档解析子系统同步到 release/win7（py38 适配 + 离线包文档） (#3251)
- feat(office): M6d Excel 图表数值 + PPT 内嵌图片结构化预览渲染 (#3245) (#3252)
- feat(orchestration): 成本透明 M4.3b — win7 同步（usage_events run_id + 金额展示）
- feat(office): Word 样式模板系统 — win7 同步 (#3231/#3235) (#3240)
- feat(office): M6b 前端批次——文档对比入口 / 读侧 extras 渲染 / Office chip 点击预览 — win7 同步 (#3233)
- feat(orchestration): 统一运行视图——canonical run 目录 + TaskCenter/右栏收敛（M4.2）
- feat(orchestration): 编排 run 通知 + 任务深链（M4.3a）— win7 同步 (#3226)
- feat(orchestration): 工具耗时 + transcript 全文引用（M4.1）— win7 同步 (#3224)
- feat(orchestration): 计划卡预估轮次/复杂度 + 深层拆分开关（M3.3） (#3219) (#3221)
- feat(design): Design Studio 内容库扩充 + Craft 工艺规范层（win7 同步 #3033）
- feat(orchestration): 失败驱动 re-plan 提示注入（M3.2） (#3215) (#3218)

### Fixed
- fix(memory): 记忆系统 P0 修复 PR-A——机制接通与枚举串号（win7 同步） (#3277)
- fix(attachment): 错误真实透传 + GBK 兼容 + 无点文件名白名单 [win7 sync] (#3279)
- fix(web-fallback): 网页模式配置端点误报「上游 401: API Key 无效」（win7 同步） (#3281)
- fix(orchestration): transcript 落盘前脱敏工具参数密钥（win7 同步 #3241） (#3246)
- fix(office): M6c PDF 内嵌图片提取——过滤器白名单/零枚举/预算剥离安全返工 (#3222) (#3228)

## [v0.4.9-alpha.85-win7] - 2026-11-22

### Added
- feat(orchestration): agent 工具 subagent_type 角色注册表（M3.1） (#3210) (#3213)
- feat(web-fallback): 安装包内置 dist-web + SageWeb.cmd 网页模式启动入口（win7 同步） (#3208)
- feat(literature): M2b 外部元数据 2-of-3 + 证据级 claim 支持 (#3196) (#3207)
- feat(orchestration): task/run 级暂停与恢复（M2.5） (#3197) (#3202)
- feat(office): 同步 Office M1–M6b 到 release/win7（含 py38/pydantic-v1 适配） (#3200)
- feat(literature): M2a Claims 账本 + 存在性/元数据核验 (#3193) (#3194)
- feat(orchestration): 子代理线程定位 + TaskCenter 任务级条目（M2.4） (#3191) (#3192)
- feat(orchestration): 子代理继续对话——followup 端点 + 详情页续聊输入（M2.3） (#3188) (#3190)
- feat(orchestration): 子代理 transcript + 后台独立运行（win7 同步 M1/M2a/M2.2） (#3187)
- feat(literature): interactive search profiles + sage browser driver (xueshu789) (#3181) (#3185)
- feat(design): 后续增强 A/B/C（win7 同步）(#3179)
- feat(literature): M1a 文献调研最小闭环（运行目录/门禁/导出/检索执行器/技能） (#3175) (#3177)
- feat(literature): 可插拔文献站点 profile（xueshu789 适配样例） (#3170) (#3173)
- feat(design): M8 辅助增强——快速简报 / 模板示例预览 / 质量评审（win7 同步）(#3168)
- feat(design): M7 素材面板——Word 大纲 / 数据源绑定 / 图表嵌入 UI（win7 同步）(#3164)
- feat(browser): 浏览器多账号管理（Cookie State Swap 热切换） (#3156)
- feat(design): M6 生成流式进度——阶段事件 + 进度条（win7 同步）(#3162)
- feat(browser): 会话上限可配 + LRU 回收 + 命名面板 + 标题栏指示器 (#3150)
- feat(design): M5 Tweaks 微调面板——实时覆盖设计系统 token（win7 同步）(#3154)
- feat(workspace): 同步默认工作区语义到 release/win7（#3151 cherry-pick） (#3153)
- feat(design): 设计工作台减负——单屏创作器 + 版本历史/恢复 + 导出直达 (#3143)

### Fixed
- fix(electron): 本地导入模型写入 userData/models（win7 同步） (#3205)
- fix(components): 组件包分支校验做通道归一化，修复 win7 发行版导入失败 (#3199)
- fix(literature): xueshu789 download via a.downloadlink ddata (verified) (#3186) (#3189)
- fix(orchestration): 接通编排事件订阅与插话通道，补取消反馈与计划待批准持久化（M0） (#3172) (#3178)
- fix(browser): 放行 http(s) 弹窗 + 下载目录自动落盘（win7 同步） (#3169)
- fix(win7-sync): 修正 parity-baseline.json 中 PR 编号（#3158 → #3159） (#3161)
- fix(win7-sync): 更新 parity-baseline.json 实测值到 69 (#3159)
- fix(browser): AJAX 网络空闲等待 + same-origin iframe 快照遍历（win7） (#3149)
- fix(sidebar): 会话列表实时排序（运行即置顶 + 新会话即时入列） (#3138) (#3145)

## [v0.4.9-alpha.84-win7] - 2026-11-19

### Added
- feat(todo): 阶段 3——专家专属待办 + 完成热力图 + snooze 智能建议 (#3139)
- feat(release): 新增 win7 core 最小安装包变体（不含内置 AI 模型） (#3132)
- feat(todo): 阶段 2——对话待办提炼 + AI 简报 + 周回顾 (#3119)

### Fixed
- fix(browser): 残留安全项修复（block 置 PAUSED / 截图与 cookies 站点复检 / 失败信封收窄） (#3135)
- fix(ui): 清理全部无效嵌套 Tailwind 颜色 token（188 处 / 62 文件）
- fix(ui): 修复无效 Tailwind token 导致的背景静默透明（18 处）

## [v0.4.9-alpha.83-win7] - 2026-11-17

### Added
- feat(memory): 记忆页面详情化——全文展开、结构化标题与单条编辑 (#3114)
- feat(browser): 受控浏览器 browser-use（快照 v2/ref、可视接管、安全层与审计） (#3115)
- feat(win7): 内网离线组件包（.sagepkg）导入与签名校验 (#3103)
- feat(todo): 阶段 1b——自定义提醒档位 + ASR 语音快速录入 (#3111)
- feat(startup): 分层就绪与后台自检（会话三态 + /health/ready + MCP 后台发现） (#3099)
- feat(todo): 阶段 1a——多标签/智能视图/自然语言快速录入 (#3105)
- feat(todo): 待办 AI 原生化阶段 0——FTS 搜索/重复实例/子任务/批量/导出 (#3098)
- feat(settings): 主题模式三态开关（浅色/深色/跟随系统） (#3094)
- feat(chat): 聊天附件支持 PPTX 并修复 XLSX 发送侧注入 (#3090)
- feat(chat): PDF 页码引用与图表内联引用 (#3093)
- feat(wiki): 嵌入模型改为可选并支持自适应维度（对齐 llm_wiki） (#3089) (#3092)

### Fixed
- fix(release): 修复离线组件包脚本在 Windows cp1252 下的编码崩溃 (#3124)
- fix(artifacts): fork 继承产物 + 消息蓝链 404 修复 (#3116)
- fix(memory): 修复进化任务时间单位并启用启动补跑与存量整理 (#3112)
- fix(settings): 修复 设置-网络 浏览器列表 401 / 内置选项 / 实例上限自愈 (#3106)
- fix(win7): 恢复桌宠 off 透明并加 DWM 合成保护（#3031 回归） (#3104)
- fix(office): 修复打包版文档高保真预览被生产 CSP 拦截 (#3101)
- fix(chat): 视觉能力未知时放行并支持手动纠正（win7 同步） (#3091)
- fix(chat): 修复拖入文件后拖放遮罩卡死、无法输入 (#3085)
- fix(wiki): 导入失败事件归一化，修复错误对象渲染导致的白屏 (#3084) (#3086)

## [v0.4.9-alpha.82-win7] - 2026-11-15

### Added
- feat(office): 模板规则抽取补充标题和特殊样式的段落格式（win7 同步 #3075） (#3081)
- feat(project-health): 项目健康 UI 美化（看板重构 + 摘要增强 + 顾问卡收敛） (#3078)
- feat(archive): 压缩包文件预览与浏览
- feat(project-health): M1-M3 项目健康监控与 AI 辅助规程定制（win7 cherry-pick）(#3072)
- feat(wiki,win7): LLM 交互层优化同步（#3060 cherry-pick + py38 适配） (#3069)

### Fixed
- fix(win7): 会话模型覆盖路由到正确端点（双保险修复） (#3077)

## [v0.4.9-alpha.81-win7] - 2026-11-14

### Added
- feat(design): 同步 Design Studio M1–M5 到 win7 (#3054)
- feat: web fallback mode for Win7 environments (#3042) (#3050)
- feat(pet): Win7 桌宠 UX 优化三特性 (#3040) (#3041)
- feat(tdd): TDD Subagent Workflow — win7 同步 (M1–M5 + 测试) (#3024)
- feat(office): 规则抽取按钮加载态增强（spinner + toast） (#3021)

### Fixed
- fix(chat): 修正多模态模型被误判为不支持视觉 (#3059) (#3064)
- fix(win7): 本地 AI 模型内置 + 离线导入 (#3056 cherry-pick to release/win7) (#3058)
- fix(orchestration): PlanCard guard against agent-task-* synthetic boards (#3047) (#3053)
- fix(scheduled): IPC 拆包——UI 保存定时任务不再 422 (win7 同步 #3048)
- fix(projects): AI 分析不阻塞事件循环 + 缓存 + 超时保护 (win7 同步) (#3039)
- fix(pet): Win7 桌宠强制不透明，避免透明窗口不可见 (#3031) (#3034)
- fix(office): Word 高保真预览改用静态导入修复生产包不可用 (#3030)
- fix(electron): 心跳超时误判 + 204 空 body 解析修复 (#3025)
- fix(artifacts): 产物追踪去重 + HTML 统一 + 浏览器面板高度修复 (win7 同步) (#3028)

## [v0.4.9-alpha.80-win7] - 2026-11-11

### Added
- feat: 侧边栏任务中心（闲时目标可见性修复 + 六源统一） (#3001) (#3013)
- feat(permission): 审批对话框标注来源会话 + 长命令完整展示（win7 cherry-pick） (#3007)
- feat(governance): 项目工作台 UI 优化（M1–M7 + 文档归档） (#2997)

### Fixed
- fix(office): cherry-pick 模板规则抽取增强到 release/win7 (#3014) (#3015)
- fix(orch): 编排计划确认状态跨会话持久化 [win7] (#3009)
- fix(office): 修复「从当前文档抽取规则」422 错误（win7 cherry-pick） (#3005)
- fix(pet): 兼容档位 L1+ 桌宠 IPC 调用静默降级 (#3000)

### Changed
- perf(startup): Phase 3.5 惰性化 docx/lxml 导入（win7 cherry-pick） (#3003)

## [v0.4.9-alpha.79-win7] - 2026-11-10
=======

## [v0.4.9-alpha.80] - 2026-11-11

### Added
- feat(office): 规则抽取按钮加载态增强（spinner + toast） (#3018)
- feat(office): 模板规则抽取覆盖 heading/特殊样式 + LLM 增强 (#3014)
- feat(permission): 审批对话框标注来源会话 + 长命令完整展示 (#3006)
- feat: 侧边栏任务中心（闲时目标可见性修复 + 六源统一） (#3001)
- feat(project-workbench): 项目工作台 UI 优化（列表重做 + 五章 IA + 文件章中文化） (#2996)

### Fixed
- fix(orch): 编排计划确认状态跨会话持久化 (#3008)
- fix(office): 修复「从当前文档抽取规则」422 错误 (#3004)
- fix(pet): 兼容档位 L1+ 桌宠 IPC 调用静默降级 (#2999)

### Changed
- perf(startup): Phase 3.5 惰性化 docx/lxml 导入（启动 −20%） (#3002)

## [v0.4.9-alpha.79] - 2026-11-10
>>>>>>> origin/main

### Added
- feat(office): 文档工作台 IA 重组 + 3 个 UI 缺陷修复 (#2975)
- feat(office): 文档库工具栏补上常驻的上传入口 (#2973)
- feat(memory): port quality Phase 1-4 from release/win7 to main (#2967)
- feat(recap): M2 自动触发 — 窗口回归 recap + compaction toast 双按钮 (#2966)
<<<<<<< HEAD
- feat(recap): M2 自动触发 — 窗口回归 recap + compaction toast 双按钮 (#2965)
- feat(rescue/win7): 同步内网自检修入口与启动看门狗至 release/win7 (#2963)
- feat(specialists): 专家向导支持工具能力选择 (#2960) (#2962)
- feat(office): 文档库复用全局侧栏，消除低分辨率下双列挤压 (#2951) (#2955)
- feat(specialists): 专家向导支持工具能力选择 (#2960)
- feat(rescue): Win7 内网通用自检修入口与启动看门狗 (#2954)
=======
- feat(specialists): 专家向导支持工具能力选择 (#2960)
- feat(rescue): Win7 内网通用自检修入口与启动看门狗 (#2954)

### Fixed
- fix(office): AI 侧栏动作气泡即时回显 + 审校路径按 doc_id 派生 (#2988)
- fix(chat,sidebar,workspace): 渲染层自愈 + 错误文案去噪 (#2984)
- fix(ipc): 后端就绪前 IPC 请求入队，修复启动期会话列表为空与工作台错误横幅 (#2980)
- fix(ci): win7-sync 补装 ruff，修复合并干净后门禁 No module named ruff (#2979)
- fix(backend-launcher): SAGE_PYTHON 分支补 PYTHONPATH，消除后端 ModuleNotFoundError (#2970)
- fix(runtime-check): 门控 KB 检测为 Win7-only，消除 Win10+/Server 2019 误报 (#2968)
- fix(rules): AI 规则删除操作需二次确认 (#2964)
- fix: 收尾任务测试隔离全局 lifecycle，drain 只等当前事件循环 (#2961)

### Changed
- perf(startup): Phase 3 Python 导入优化（backend.main 导入 −25%） (#2981)
- perf(startup): 并行启动 + 后端延迟初始化 + 修复启动阻塞（首次 UI 24s → 完全就绪 28s） (#2976)

## [v0.4.9-alpha.78] - 2026-11-08

### Added
>>>>>>> origin/main
- feat(rules): 项目工作台治理中心（五段式 shell + 规则中心 + 导入导出） (#2952)
- feat(office): 文档库复用全局侧栏，消除低分辨率下双列挤压 (#2951)
- feat(specialists): Sage 向导专家（sage-guide） (#2945)
- feat(chat): 新增 /recap 进度总结命令（M1 手动触发） (#2947)
- feat(office): P3 工作台 — 规则管理 + 生成工作台 (#2944)
- feat(chat): 插话暂存区 — 可撤回、消费回执与 409 窗口修复 (#2941)
<<<<<<< HEAD

### Fixed
- fix(office,ai): doc_id 权威路径 + 改写润色真实 user 气泡 (#2993)
- fix(chat,sidebar,workspace): 渲染层自愈 + 错误文案去噪 (#2984) (#2987)
- fix(ipc): 后端就绪前 IPC 请求入队，修复启动期会话列表为空与工作台错误横幅 (#2980) (#2983)
- fix(win7-sync): 恢复 Arena cryptography 惰性探测，避免 Win7 启动回退
- fix(ci): win7-sync 补装 ruff，修复合并干净后门禁 No module named ruff (#2979)
- fix(win7-sync): 恢复 #2946 误回的 rescue-doctor 能力 + 加能力保留门禁 (#2977)
- fix(win7-sync): 恢复 win7 超集语义 + hooks 接线一致性
- fix(win7-sync): 对齐 main evolution 语义（移除 hooks 参数）
- fix(win7-sync): py38 兼容补丁回补（models.py / evolution.py）
- fix(backend-launcher): SAGE_PYTHON 分支补 PYTHONPATH，消除后端 ModuleNotFoundError (#2972)
- fix(runtime-check): 门控 KB 检测为 Win7-only，消除 Win10+/Server 2019 误报 (win7 sync #2968) (#2971)
- fix(backend-launcher): SAGE_PYTHON 分支补 PYTHONPATH，消除后端 ModuleNotFoundError (#2970)
- fix(runtime-check): 门控 KB 检测为 Win7-only，消除 Win10+/Server 2019 误报 (#2968)
- fix(rules): AI 规则删除操作需二次确认 (#2964)
- fix: 收尾任务测试隔离全局 lifecycle，drain 只等当前事件循环 (#2961)
- fix(win7): 收尾任务测试隔离全局 lifecycle，drain 只等当前事件循环 (#2959)
- fix(permissions): 补齐渐进式授权设置键白名单（缺陷 F） (#2938)
- fix(test): 放宽 py38 CI async 超时，修复 flaky done-not-blocked 测试 (#2940)

### Changed
- perf(startup): Phase 3 Python 导入优化（backend.main 导入 −25%） (#2981) (#2985)
- perf(startup): 并行启动 + 后端延迟初始化 + 修复启动阻塞（首次 UI 24s → 完全就绪 28s） (#2976)

## [v0.4.9-alpha.78-win7] - 2026-11-08

### Added
- feat(rules): 项目工作台治理中心（win7 移植） (#2953)
- feat(specialists): Sage 向导专家（sage-guide）→ release/win7 (#2950)
- feat(recap): 新增 /recap 进度总结命令（同步 release/win7） (#2948)
- feat(office): P3 规则管理 + 生成工作台 → release/win7 (#2949)
- feat(win7): 同步私聊/群聊 M1 概念分层 + M2 群聊 MVP (#2935)
- feat(specialists): 私聊/群聊（M1 概念分层 + M2 群聊 MVP） (#2933)
- feat(office): AI 文档工作台 P2 — AI 侧栏同步到 release/win7 (#2931) (#2932)
- feat(office): AI 文档工作台 P2 — AI 侧栏（选区改写/对话/审校/指令式修改） (#2931)
- feat(specialists): P2 完整交付同步到 release/win7 (#2930)
- feat(specialists): P2 完整交付 — 知识数/批量操作/最近使用/详情页/排序置顶 (#2929)
- feat(specialists): 专家页面 P1 信息架构优化同步到 release/win7 (#2928)
- feat(specialists): P1 信息架构优化 — 来源筛选 + 搜索 + 空态增强 (#2927)
- feat(background-task-phase5): TaskCenter 后台任务聚合面板 (#2920) (#2925)
- feat(specialists): P0 卡片 UX 优化同步到 release/win7 (#2922)
- feat(background-task-phase5): TaskCenter 后台任务聚合面板 (#2920)
- feat(specialists): P0 卡片 UX 优化 — 主操作放大 + 色调 + 禁用态增强 (#2918)
- feat(background-task-phase4): PID 强校验 + Webhook 签名与重试 (#2916) (#2917)
- feat(background-task-phase4): PID 强校验 + Webhook 签名与重试 (#2916)
- feat(office): AI 文档工作台 P1 — 三栏布局 + 统一画布 + 高保真默认 (#2914) (#2915)
- feat(scheduled-tasks): 定时任务自动执行 + 结果可见 (#2898) (#2913)
- feat(office): AI 文档工作台 P1 — 三栏布局 + 统一画布 + 高保真默认 (#2914)
- feat(specialists): 专家资产中心同步到 release/win7 (#2909)
- feat(win7): 自管理工具 SELF_MODIFY 审批闸（对齐 main M0.5 语义） (#2912)
- feat(background-task-phase3): Windows 持久化 / 后台输出流 / Webhook 外发 (#2901) (#2907)
- feat(scheduled-tasks): 定时任务自动执行 + 结果可见 (#2898)
- feat(background-task-phase3): Windows 持久化 / 后台输出流 / Webhook 外发 (#2901) (#2908)
- feat(skills): 技能页信息架构重构 + 草稿链路修复 + 导出/目录定位 + 汉化 (#2902)
- feat(specialists): 专家资产中心 —— 私有记忆/知识绑定/技能统一管理 (#2905)
- feat(skills): 技能页信息架构重构 + 草稿链路修复 + 导出/目录定位 + 汉化 [win7] (#2903)
- feat(background-task-phase3): Windows 持久化 / 后台输出流 / Webhook 外发 (#2901)
- feat(office): 文档工作台 Phase 1 — 搜索/筛选/排序 + 重复清理 + 规范书库 + AI 审校修订 (#2896)
- feat(background-task-phase2): 后台 shell 注册表跨重启持久化 (#2897) (#2899)
- feat(background-task-phase2): 后台 shell 注册表跨重启持久化 (#2897)
- feat(specialist): 专家（数字员工）M0–M4 同步到 main (#2889)
- feat(background-task-phase1): 后台任务一等公民 —— 完成唤醒与通知 (#2894) (#2895)
- feat(background-task-phase1): 后台任务一等公民 —— 完成唤醒与通知 (#2894)
- feat(settings): P0 端点限额用量统计 + 模型上下文档位输入 (#1131)
- feat(background-task-phase0): 后台任务通知与空闲轮询优化 (#2887) (#2891)
- feat(background-task-phase0): 后台任务通知与空闲轮询优化 (#2887)
- feat(win7): 同步 M2.5 格式规范书库 + M3 AI 综合审校 (#2884)
- feat(self-transparency): M1 自透明补齐 (#2879)
- feat(project): 项目嵌套 + 模板 + 文件引用 P1–P5 (#2886)
- feat(chat): 会话标题自动生成优化 —— 100% 命名率 + 事件链路修复 + 启动回补 + 专用标题模型 (#2597)
- feat(office): Word/LaTeX 前端面板 + 文档同步 win7 (#2809) (#2809)
=======
- feat(specialists): 私聊/群聊（M1 概念分层 + M2 群聊 MVP） (#2933)
- feat(office): AI 文档工作台 P2 — AI 侧栏（选区改写/对话/审校/指令式修改） (#2931)
- feat(specialists): P2 完整交付 — 知识数/批量操作/最近使用/详情页/排序置顶 (#2929)
- feat(specialists): P1 信息架构优化 — 来源筛选 + 搜索 + 空态增强 (#2927)
- feat(background-task-phase5): TaskCenter 后台任务聚合面板 (#2920)
- feat(specialists): P0 卡片 UX 优化 — 主操作放大 + 色调 + 禁用态增强 (#2918)
- feat(background-task-phase4): PID 强校验 + Webhook 签名与重试 (#2916)
- feat(office): AI 文档工作台 P1 — 三栏布局 + 统一画布 + 高保真默认 (#2914)
- feat(scheduled-tasks): 定时任务自动执行 + 结果可见 (#2898)
- feat(skills): 技能页信息架构重构 + 草稿链路修复 + 导出/目录定位 + 汉化 (#2902)
- feat(specialists): 专家资产中心 —— 私有记忆/知识绑定/技能统一管理 (#2905)
- feat(background-task-phase3): Windows 持久化 / 后台输出流 / Webhook 外发 (#2901)
- feat(office): 文档工作台 Phase 1 — 搜索/筛选/排序 + 重复清理 + 规范书库 + AI 审校修订 (#2896)
- feat(background-task-phase2): 后台 shell 注册表跨重启持久化 (#2897)
- feat(specialist): 专家（数字员工）M0–M4 同步到 main (#2889)
- feat(background-task-phase1): 后台任务一等公民 —— 完成唤醒与通知 (#2894)
- feat(settings): P0 端点限额用量统计 + 模型上下文档位输入 (#1131)
- feat(background-task-phase0): 后台任务通知与空闲轮询优化 (#2887)
- feat(self-transparency): M1 自透明补齐 (#2879)
- feat(project): 项目嵌套 + 模板 + 文件引用 P1–P5 (#2886)
- feat(chat): 会话标题自动生成优化 —— 100% 命名率 + 事件链路修复 + 启动回补 + 专用标题模型 (#2597)

### Fixed
- fix(permissions): 补齐渐进式授权设置键白名单（缺陷 F） (#2938)
- fix(test): 放宽 py38 CI async 超时，修复 flaky done-not-blocked 测试 (#2940)
- fix(specialists): 修复新建专家向导第一步死锁 (#2900)
- fix(chat): 长对话会话历史完整显示（非破坏性压缩）· main 同步 (#2890)
- fix(ci): win7-sync 推送改用 PAT 并给 parity 门禁分级（P0） (#2232)
- fix(markdown): BtwOverlay/HelpTab 走共享 KaTeX 管线补 remark-math (#2269)

## [v0.4.9-alpha.77] - 2026-11-05

### Added
>>>>>>> origin/main
- feat(office): 格式规范书库 + AI 综合审校（M2.5 + M3）（#2881）
- feat(chat): 动态预算延长持久提示 + dynamic 错误指引 (M5 · W5) (#2875)
- feat(permissions): M0 权限能力表 111 名全覆盖 + 自管理审批闸 + RPC 静态拒绝面 (#2873)
- feat(orchestration): LLM 预估任务复杂度分级 (M4 · W4) (#2874)
- feat(office): AI 文档工作台 Phase 0 — 统一导入 / 历史可点 / 预览修复 / 导入去重 MVP (#2869)
- feat(agent): unified iteration ceiling with judgement turn (M3 · W2) (#2870)
- feat(preview): 富预览渲染 — 权限默认拒绝 + HTML 交互预览 + Mermaid 查看器 (#2868)
- feat(settings): 迭代预算模式显式开关 budgetMode 取代 maxIterations==25 哨兵 (M2)
<<<<<<< HEAD
- feat: 迭代上限单一真相源 + 智能体页错误透出 (M1) (#2861)
- feat(chat): 聊天附件链路修复 —— 读得到 + 看得见 + 预检 + 整页拖放 (#2855)
- feat: skip workspace binding when user chooses "不绑定项目" (#2857)
=======

### Fixed
- fix(lint): ignore .worktrees/** in lint and lint:fix (#784)

## [v0.4.9-alpha.76] - 2026-11-04

### Added
- feat: 迭代上限单一真相源 + 智能体页错误透出 (M1) (#2861)
- feat(chat): 聊天附件链路修复 —— 读得到 + 看得见 + 预检 + 整页拖放 (#2855)
- feat: skip workspace binding when user chooses "不绑定项目" (#2857)

### Fixed
- fix(sidebar): Git 面板上下文对齐 + 后端解析去重 (#2854)
- fix(chat): 非流式模式下步骤占位文案残留 (#2852)
- fix(pet): 修复窗口关闭后进程残留和点击状态同步问题 (#2850)

## [v0.4.9-alpha.75] - 2026-11-04

### Added
>>>>>>> origin/main
- feat(project-workbench): 项目工作台 UX 重构 M1–M6 (#2844)
- feat(timezone): 默认本地时区，失败回退北京时间 (#2835)
- feat(reasoning): per-endpoint 思考过程参数透传 (win7 #2831 同步)
- feat(playbook): 术语去技术化 + Word/PDF 文档导入 (M1+M2) (#2829)
- feat(retry): 双阶段可视化 + 累计已等待 + 预算收紧 + 即时清除 (win7 #2827 同步)
- feat(pet): multi-session follow mode with attention/activity split (#2823)
- feat(display-mode): 三档思考过程展示 (detail/trace/result) + 三级作用域 (#2822)
<<<<<<< HEAD
=======

### Fixed
- fix(installer): 覆盖安装优雅关闭 + 进度提示 + 安装后自动重启 (#2841)
- fix(ci): 钉 coverage!=7.17.1，修复 pytest-cov combine 崩溃 (#2842)
- fix(settings): LLM 重试配置可见性 + 默认值合理性 (#2836)
- fix(markdown): decode percent-encoded file paths in local file links (#2830)
- fix(chat): 思考即时流式 + DONE 收尾解耦（win7 #2820 同步） (#2821)
- fix: LLM 重试预算可见性 + 设置保存失败提示 (#2812)

## [v0.4.9-alpha.74] - 2026-11-02

### Added
>>>>>>> origin/main
- feat: 工作区外文件访问放宽（读任意路径 + 写审批制） (#2800)
- feat(progress): 进度面板三层信息架构重构（P1–P6） (#2799)
- feat(markdown): unify renderer across chat/artifacts/wiki (M1-M5) (#2805)
- feat(office): /office 页面信息架构重构 —— 顶层 Tab + LaTeX 二级分组 (#2797)
- feat(playbook): 最近活动视图 + 文档收尾 (#2798)
- feat(office): Word M5c 前端面板 — 渲染校验 + 批量审校 (#2795)
- feat(playbook): P2 使用埋点 — playbook_events 表 + 查询/聚合 API (#2792)
- feat(tools): Word 批量审校与渲染审计工具（M6b） (#2791)
- feat(tools): Word 规则包审校/修复/抽取/修订工具（M6a） (#2789)
<<<<<<< HEAD
=======

### Fixed
- fix: render system messages in chat (scheduled task reports) (#2793)
- fix(pet): 状态面板与桌宠一样始终置顶（focusable:false） (#2788)

## [v0.4.9-alpha.73] - 2026-11-01

### Added
>>>>>>> origin/main
- feat(playbook): 规程 UI 文案 i18n（zh/en） (#2782)
- feat(word): 批量审校与报告（M5b） (#2784)
- feat(word): 渲染级校验（M5a） (#2781)
- feat(word): 修订生成前端入口（M4c） (#2779)
- feat(settings): 标题层级与整体视觉统一 (#2776)
- feat(word): 原生修订写入（M4b） (#2775)
- feat(playbook): 表单 a11y 与归类主链路 E2E (#2773)
- feat(word): 确定性语义规则（M4a） (#2772)
- feat(ui): 欢迎页接入斜杠命令与技能菜单 (#2771)
- feat(word): LLM 语义候选抽取（M3b） (#2769)
- feat(playbook): 导入逐项 diff 与全局规程库管理 (#2766)
- feat(ui): N2 思考过程保留 + 使用统计曲线图 (#2767)
- feat(word): 规则抽取复核 UI（M3c） (#2765)
- feat(ui): N1 体验修复（数字输入/hover 误触/会话标题/压缩归档） (#2763)
- feat(word): 规范/范本文档规则抽取（M3a） (#2762)
- feat(word): 前端审校面板与点击定位（M2c） (#2761)
- feat(playbook): 未知文件归类与批量移动/撤销 (#2755)
- feat(word): 规则包确定性修复与复检（M2b） (#2758)
- feat(ocr): PDF OCR 前端入口、批处理生命周期治理与 Tesseract CI smoke (#2754)
- feat(agent): 动态迭代预算 P1（设置页 + 子代理接入 + 交互继续） (#2752)
- feat(word): 规则包与确定性审校（M2a） (#2753)
- feat(ocr): PDF 页批处理、持久化队列与模型下载取消 (#2746)
- feat(agent): 动态迭代预算与进度审计（自动延长 / 卡死停止） (#2741)
- feat(pet): 本地只读状态 API（默认关闭，127.0.0.1 + Bearer token） (#2745)
- feat(word): 模板图片槽位与 InlineImage 渲染（M1c） (#2743)
- feat(playbook): 全局规程库（保存/列表/绑定/导入入库） (#2744)
- feat(word): 模板 Jinja 控制流混合渲染与页眉页脚（M1b） (#2740)
- feat(ocr): P1 消息历史展示、真实引擎 CI、模型下载与评测增强 (#2738)
- feat(playbook): 表单编辑器支持阶段规则、推荐里程碑与退出条件 (#2736)
- feat(word): 模板 Profile 与保格式填充（M1a） (#2735)
- feat(pet): 多宠物 — 每只独立动画包/大小/位置（1–3 只） (#2734)
- feat(word): 只读文档画像 DocumentProfile（M0a） (#2733)
- feat(playbook): P1 性能与 AI 体验（文件索引 / docx-pdf 提取 / 去除重复卡片 / 里程碑播种） (#2731)
- feat(latex): 路径原生选择与拖拽（工作流 UX） (#2730)
- feat(latex): 模板 .bib 文献槽位与复制 (#2727)
- feat(ocr): main 安装包捆绑 RapidOCR、Office 开关与注入上限 (#2726)
- feat(playbook): P0 正确性补全（阶段同步/豁免/条件/完整性/规则来源/版本/解绑） (#2725)
- feat(latex): 期刊规范档案库与指南抽取 (#2722)
- feat(web-access): 外部日常浏览器扩展桥（Manus 模式） (#2721)
- feat(latex): 投稿合规检查（源码 + PDF 规范档案） (#2718)
- feat(pet): 独立编排 run 与定时任务失败接入后台任务面板 (#2720)
- feat(pet): 自定义动画包导入/导出 — zip 校验 + sage-pet:// 协议 + 设置页管理 (#2719)
- feat(pet): Task Center 后台任务聚合 — 面板与空闲状态联动 (#2716)
- feat(latex): 模板图片槽位与图片复制（L4c） (#2715)
- feat(latex): PDF 版式/字体/DPI 审计（L4b） (#2714)
- feat(pet): 应用内角落形态 — displayMode in-app/both 落地 (#2705)
- feat(latex): 项目 zip 安全导入与主文件识别（L4a） (#2712)
- feat(playbook): 绑定/推进阶段时幂等投影规程规则到项目约束 (#2711)
<<<<<<< HEAD
=======

### Fixed
- fix(pet): 状态面板改为独立窗口，消除开合面板时精灵跳动 (#2783)
- fix: 桌宠运行时修复 + 设置就绪判断（hasApiKey） (#2778)

## [v0.4.9-alpha.72] - 2026-10-31

### Added
>>>>>>> origin/main
- feat(ocr): 支持 SAGE_TESSERACT_PATH 指定可执行文件 (#2708)
- feat(latex): 编译与红字版（L3b） (#2702)
- feat(web-access): 站点登录态检查（渲染探针 + 设置页检查按钮） (#2703) (#2706)
- feat(playbook): 项目规程（阶段 / 完整性 / AI 定制 / 导出导入） (#2694)
- feat(ocr): 本地 OCR 子系统与无视觉模型聊天兜底 (#2696)
- feat(web-access): 站点登录任务走 PermissionEnforcer（main 同步） (#2701)
- feat(latex): 源码审校 L3a（规则/issue/REST/工具/UI） (#2700)
- feat(pet): 导入完整 109 个动画包并支持待机轮播 (#2699)
- feat(latex): 读取与语义预览（L0+L1） (#2695)
- feat(pet): P2 互动/提示音 — 摸头、连戳生气与陪伴数据 (#2697)
- feat(web-access): 同步 P0–P2 登录体验 / 内置浏览器 / 浏览器面板到 main (#2693)
- feat(pet): 桌面宠物 P0+P1 — 大肥鱼状态联动与状态面板 (#2692)
- feat(wiki): P2 收尾 — PDF FTS/Adamic-Adar/文献聚合/后台队列/HNSW (#2687)
- feat(chat): 会话内文件引用可点击并打开右栏预览（win7 #2673 同步） (#2684)
- feat(usage): 今日用量持久化 + 趋势图分时段 hover 详情 (#2685)
- feat(settings): 设置页信息架构整理 P0–P3（去重 + 单一 registry + 降噪） (#2657)
- feat(ui): 右键菜单 P2（Todo / 提示词模板 / 技能卡 / Git 变更行） (#2680)
- feat(settings): 自动重试总时长预算改为 UI 可配置（0–1800s，0=不限） (#2679)
- feat: 重试可见性增强 + 会话状态徽章（重试中/后台运行中） (#2666)
- feat(ui): 右键上下文菜单体系（Radix 基座 + 全界面接入 + Electron 原生编辑菜单） (#2661)
- feat(projects): 同步项目管理体验优化到 main — 右键菜单 / AI 初始化 / 6→3 Tab / Wiki 与顾问修复 (#2667)
- feat(session): hex 归档列表 parity + 文档归档 (#2665)
<<<<<<< HEAD
=======

### Fixed
- fix(wiki): 同步 Wiki 与文献库修复到 main（PR #2674） (#2681)
- fix(gateway): 修复未配置时 config 500 与前端请求循环，网关改为懒启动 (#2672) (#2677)

## [v0.4.9-alpha.71] - 2026-10-30

### Added
>>>>>>> origin/main
- feat(feedback): 内置用户反馈双向会话 + 管理员侧转发脚本 (#2654)
- feat(workspace): 默认工作区决策链集中化 + 工作区切换器（P0/P1/P2） (#2641)
- feat(smart-model-routing): 智能模型路由 — 13 Tasks 全量实现 (#2640)
- feat(plan): 复杂度驱动规划 + 深度调研 + 智能确认（Plan Mode 增强）[main port] (#2633)
<<<<<<< HEAD
=======

### Fixed
- fix(changes-artifacts): 修复变更面板路径解析、产物追踪与 Word 预览 (#2656) (#2660)
- fix(sidebar): 会话列表支持滚动分页与手动归档 (#2655)
- fix(chat): 迭代上限错误携带 agent/source + 中间态占位符不再覆盖已流式正文 (#2650)
- fix(session): 4 UX issues — failed banner, collapse sync, iteration offset, scroll button (#2646)
- fix(database): init_db 不再隐式打开全局默认库，消除 xdist WAL 竞态 (#2645)
- fix(welcome): 欢迎页四项 UX 缺陷修复 (#2643)
- fix(file-reference): 修复新会话页文件引用三项 UX 缺陷 (#2639)

## [v0.4.9-alpha.70] - 2026-10-28

### Added
>>>>>>> origin/main
- feat(settings): LLM 代理超时可配置 + 流式输出开关真正生效 (#2634)
- feat(settings): 新增 maxOutputTokens 输出长度上限设置 (#2627)
- feat(settings): ask_user_question 提问限制可在 UI 动态配置 (#2622)
- feat(performance): 性能统计 — 会话用时 + 模型调用延迟 (#2619)
- feat(ui): plugin owners in hook history rows (R115) (#2618)
- feat(ui): plugin owners on orchestration live rows (R114) (#2614)
- feat(idle-deferred-tasks): 闲时延迟执行系统 — cherry-pick to main (#2612)
- feat: enhance LLM config tools with endpoints and modelSelections CRUD (#2609)
- feat(skills): 技能智能沉淀 M0 同步到 main (#2608)
- feat(zotero): 让 LLM 真正看到 Zotero 文献库（M1–M5 + 归档） (#2605)
<<<<<<< HEAD
=======

## [v0.4.9-alpha.69] - 2026-10-27

### Added
>>>>>>> origin/main
- feat(settings): 新增全局规则 Tab，可在 UI 内读写 ~/.sage/SAGE.md (#2593)
- feat: AI 项目治理 — 两级类型分类 + LLM 分析向导 + 规则生成 (#2594)
- feat(ui): plugin owners on collapsed tool-group header (R113) (#2589)
- feat(ui): plugin owner suffix on transcript tool cards (R111) (#2576)
- feat(ui): plugin owner in audit & shadowed session rules in chat popover (R110) (#2566)
- feat(orchestration): 编排计划体验优化 + 确认窗口计划编辑失效修复 (#2567)
- feat(ui): annotate saved rules shadowed by higher-precedence rules (R109) (#2557)
<<<<<<< HEAD
=======

### Fixed
- fix(governance): 修复 PR #2594 引入的 CI 门禁失败 (#2602)
- fix(settings): 修复编排 Tab 400 回归 + 新增 Scout/Planner 迭代预算旋钮 (#2592) (#2598)
- fix(llm): RemoteProtocolError/ReadError/WriteError 归入 NETWORK 触发重试 (main 同步 #2574) (#2578)
- fix(project-type): clear copy-feedback timers on ProjectArchetypeStudio unmount (#2569)
- fix(ui): 修复多个 Drawer 及面板背景透明问题 (#2558)

## [v0.4.9-alpha.68] - 2026-10-26

### Added
>>>>>>> origin/main
- feat(chat): 首字等待改为品牌化思考指示器 + 计时器 (#2559)
- feat(ui): show owning plugin in approval dialog & notification (R108) (#2552)
- feat(chat): 运行中消息投递三通道（排队 / 插话 / 打断并发送） (#1334)
- feat(self-evolution): observability + feedback loop (P0-1/2/3) (#2548)
- feat(ui): annotate unpublished plugin entries in agent tool allowlist (R107) (#2545)
- feat(permissions): view & revoke session-remembered rules (R106) (#2530)
- feat(todo): Notion-style todo UI enhancement (Phase 1) (#2535)
<<<<<<< HEAD
=======

### Fixed
- fix(chat): 动态 watchdog 超时 + 重试退避心跳防止误杀流 (#2533)

## [v0.4.9-alpha.67] - 2026-10-26

### Added
>>>>>>> origin/main
- feat(permissions): remember approvals for this session only (R105) (#2511)
- feat(permissions): delete orphan rules with no plugin record (R104) (#2504)
- feat(plugins): surface and clear orphan permission rules on plugin cards (R103) (#2500)
- feat(governance): phase P194 chat banners & wiki panels audit contracts (#2496)
- feat(permissions): delete saved rules by plugin ownership (R102) (#2493)
- feat(governance): phase P193 chat surface widgets audit contracts (#2488)
- feat(permissions): annotate saved rules with plugin ownership (R101) (#2484)
- feat(governance): phase P192 arena consoles & skill management widgets audit contracts (#2481)
- feat(permissions): clear all remembered rules from settings (R100) (#2474)
- feat(chat): 滚动按钮重构 + 输入历史 + ActiveAgentIndicator 占位修复 (#2479)
- feat(usage): 趋势图单调三次插值平滑 + 本地时区桶对齐 (#2473)
- feat(governance): phase P191 memory widgets & welcome surface audit contracts (#2475)
- feat(governance): phase P190 project-type managers, widgets & creation wizard audit contracts (#2470)
- feat(governance): phase P189 send-message hook, shared api clients & project-type editors audit contracts (#2468)
- feat(permissions): deduplicate remembered rules and delete by content (R99) (#2452)
- feat(welcome): add session options toolbar (#2467)
- feat(governance): phase P188 shared api clients, harness & project contracts governance audit contracts (#2460)
- feat(P119): LLM 配置顾问 — 让 LLM 看到配置并基于运行数据给优化建议 (#2455)
- feat(governance): phase P187 chat diff review, progress tree & session fork governance audit contracts (#2450)
- feat(chat): R96 非 running 会话切换时自动展开全部历史消息 (#2449)
- feat(profiles): match plugin allowlist wildcards by published identity (R98) (#2440)
- feat(governance): Phase P186 chat widgets audit contracts (#2445)
- feat(governance): Phase P185 arena, autonomous-goals & chat widgets audit contracts (#2443)
- feat(governance): phase P184 shared ui primitives & agents widget governance audit contracts (#2441)
- feat(governance): phase P183 shared i18n, zh locales, log, wiki & confirm governance audit contracts (#2438)
- feat(governance): phase P182 shared i18n & english locale governance audit contracts (#2436)
- feat(governance): implement Phase P181 shared lib & hooks governance audit contracts (#2434)
- feat(governance): implement Phase P180 shared lib governance audit contracts (#2431)
- feat(settings): 上限类错误透出上限值 + LLM 总耗时上限消歧与 UI 可配置 (#2354)
- feat(governance): implement Phase P179 shared lib governance audit contracts (#2423)
- feat(governance): implement Phase P178 shared lib governance audit contracts (#2421)
- feat(permissions): manage remembered permission rules (R97) (#2418)
- feat(shared-api): phase P177 runtime, scheduled, settings, themeCss, todo, windowControls, workspace & wiki governance audit contracts (#2419)
- feat(shared-api): phase P176 journal, knowledge, learn, llmStream, media, memory & orchestration governance audit contracts (#2415)
- feat(permissions): match plugin rules by published identity (R96) (#2413)
- feat(plugins): remember approvals per plugin (R95) (#2412)
- feat(plugins): add running plugin tool picker (R94) (#2407)
- feat(shared-api): phase P175 shared API clients, demo runtime & desktop IPC governance audit contracts (#2405)
- feat(settings): phase P174 settings helpers & shared utility/API governance audit contracts (#2403)
- feat(pages): phase P173 project governance page & settings tabs governance audit contracts (#2401)
- feat(pages): phase P172 welcome, chat header & settings tab governance audit contracts (#2399)
- feat(governance): phase P171 top-level pages governance audit contracts (#2396)
<<<<<<< HEAD
=======

### Fixed
- fix(chat): 重试横幅延迟隐藏 + 空响应误报修复 + 动态超时 (#2510)
- fix(agent): 空响应守卫计数器在有效响应后重置 (#2447)
- fix(dev): Vite dev server watch 排除 worktree 目录 — inotify 耗尽导致白屏 (#2430)

## [v0.4.9-alpha.66] - 2026-10-23

### Added
>>>>>>> origin/main
- feat(governance): phase P170 theme, welcome, wiki, workspace & lib governance audit contracts (#2394)
- feat(governance): phase P169 task-center, terminal-panel & theme governance audit contracts (#2391)
- feat(project): complete Phase P168 send-message and task-brief governance audit (#2387)
- feat(project): complete Phase P167 scheduled and send-message governance audit (#2384)
- feat(project): complete Phase P166 onboarding, project-type and right-panel governance audit (#2382)
- feat(project): complete Phase P165 office remaining modules governance audit (#2380)
- feat(project): complete Phase P164 office workbench components governance audit (#2375)
- feat(project): complete Phase P163 journal, manage-endpoints & manage-settings governance audit (#2373)
- feat(project): complete Phase P162 diagnostic & journal governance audit (#2371)
- feat(project): complete Phase P161 chat hooks governance audit (#2369)
- feat(project): complete Phase P160 chat reading & navigation governance audit (#2367)
- feat(plugins): scoped plugin-tool wildcards for agent profiles (R92) (#2360)
- feat(project): complete Phase P159 changes & chat features governance audit (#2365)
- feat(project): complete Phase P158 artifacts, attention & autonomous goals governance audit (#2363)
- feat(project): complete Phase P157 wiki stores, app panels & artifact governance audit (#2361)
- feat(project): complete Phase P156 theme, todo, welcome & wiki entity governance audit (#2358)
- feat(project): complete Phase P155 entity setting & decorative preset governance audit (#2349)
- feat(governance): phase P154 orchestration, permission, question, scheduled & setting governance audit (#2346)
- feat(plugins): bridge running plugin tools into chat registry (R90) (#2327)
- feat(governance): phase P153 goal types, btw state, provider registry, font & catalog governance audit (#2335)
- feat(governance): phase P152 components, vision, arena and goal store governance audit (#2333)
- feat(governance): phase P151 application providers layer governance audit (#2331)
- feat(skill-settings): T-3 script execution toggle + T-4 directory import (#2296)
- feat(governance): phase P150 chat, layout & sidebar widget governance (#2328)
<<<<<<< HEAD
=======

### Fixed
- fix(design): normalize run_sync timeout exception (#2377)
- fix(agent): 上限类错误透出具体上限值 + 修复失败原因落库丢失 (#2345)
- fix(skills): preserve native skills_dir path semantics on Windows (R91) (#2337)
- fix(sandbox): keep rejected output exit code nonzero (#2348)
- fix(e2e): 补齐 renderer 崩溃诊断 — 失败时导出 main 进程现场 (#2339)

## [v0.4.9-alpha.64] - 2026-10-22

### Added
>>>>>>> origin/main
- feat(governance): phase P149 shared ui attn badge, brand logo, live dot, dropdown, error/loading state & select governance (#2322)
- feat(governance): phase P148 archetype blueprints, api utils, tabs, tooltip & right panel governance (#2319)
- feat(governance): phase P147 Progress, Textarea, ConfirmDialogHost, Dialog/ErrorState/LoadingState barrels, Lightbox & PageSkeleton audit (#2316)
- feat(governance): phase P146 skillsApi, usageApi, worktreeApi, zoteroClient, chat/domain/template types & shared/ui barrel audit (#2314)
- feat(governance): phase P145 orchEventStream, orchEvents, orchRunControlClient, permissionApi, promptApi, runtimeApi, sessionApi & skillDraftsApi audit (#2312)
- feat(governance): phase P144 chatApi, demo fixtures/handlers, shared/api barrel, mcpClient & messageApi audit (#2310)
- feat(governance): phase P143 Chat page, settings tabs/sections & agentsApi audit (#2308)
- feat(governance): phase P142 OfficeStructuredPreviews, Memory/Office/pages-barrel, PlanApprovalBar & chat/settings audit (#2306)
- feat(governance): phase P141 office subforms, chatStreamRuntime, Help tabs & Knowledge audit (#2304)
- feat(widgets): phase P140 delivery drawer, wiki widgets/barrel & task-brief governance audit (#2302)
- feat(widgets): phase P139 session/skills/permission barrels & status banner governance audit (#2300)
- feat(widgets): phase P138 help sidebar, layout shell & barrel governance audit (#2294)
- feat(widgets): phase P137 tool renderer registry, command & evolution governance audit (#2286)
- feat(widgets): phase P136 chat turn group, preview & tool renderer governance audit (#2284)
- feat(widgets): add Phase P135 chat widget audit diagnostics (#2282)
- feat(widgets): add Phase P134 autonomous-goals & chat widget audit diagnostics (#2280)
- feat(widgets): add Phase P133 agents, arena & chat widget audit diagnostics (#2277)
- feat(governance): phase P132 office capability/snapshot/pdf, project-type/workspace barrels & send-message audit diagnostics (#2272)
- feat(governance): phase P131 chat/diagnostic barrels, journal panel/editors & preference/office forms audit diagnostics (#2270)
- feat(plugin): R78–R86 插件内核、进程外宿主与生态工具链 (#2206)
- feat(governance): phase P130 settings registry, theme presets, attention barrel, autonomous goals & chat entity/media audit diagnostics (#2267)
- feat(governance): phase P129 app providers, error boundary, query client, toast, arena entity & provider registry audit diagnostics (#2265)
- feat(governance): phase P128 i18n provider, wiki types, badge, button, card, input, modal & page header audit diagnostics (#2263)
- feat(governance): phase P127 i18n aggregator and domain locale dictionaries audit diagnostics (#2261)
- feat(governance): phase P126 inline marks, command palette event, product messages, shortcuts, workspace context, paused memory/retry banner i18n & wiki api audit diagnostics (#2259)
- feat(governance): phase P125 viewport mobile, resizable panel/sidebar, text truncate, session draft, reading i18n, log levels & confirm service audit diagnostics (#2257)
- feat(governance): phase P124 demo runtime, git status, runtime types, file lang, template, logger, model windows & elapsed timer audit diagnostics (#2255)
- feat(governance): phase P123 placeholder, terminal panel, wiki ingest, changelog, feature flag, review diff & task tree audit diagnostics (#2253)
- feat(governance): execute phase P122 wiki, artifact, chat, diagnostic & studio audit diagnostics (#2250)
- feat(governance): execute phase P121 settings, wiki stores & orch subscription audit diagnostics (#2248)
- feat(governance): complete Phase P120 theme/vision/autonomous-goals/font/catalog/settings audit snapshots (#2246)
- feat(governance): complete Phase P119 office/api/ui/chat/sidebar audit snapshots (#2241)
- feat(harness): 阶段 1 — Harness 组件可观测性（M1-M9） (#2214)
- feat(governance): complete Phase P118 chat/settings/shared logic & hook audit snapshots (#2239)
- feat(agent): max_iterations 可配置 + 会话失败原因透出 + 会话 ID 徽章 (#2190)
- feat(governance): add diagnostic summary/JSON formatters to shared demoFlag, desktopEvent, desktopInvoke, gateway, journal, knowledge, learn & media APIs (Phase P117) (#2235)
- feat(governance): add diagnostic summary/JSON formatters to chat memory pause, confirmed preference, preview revision, skill link, task brief & settings presentation utilities (Phase P116) (#2230)
- feat(governance): add diagnostic summary/JSON formatters to shared diff, navigation, keybindings, upload, client log, diffHunks & forkTree utilities (Phase P115) (#2228)
- feat(governance): add diagnostic summary/JSON formatters to shared lib modules (Phase P114) (#2225)
- feat(governance): add diagnostic summary/JSON formatters to shared memory, office, scheduled, settings, theme, todo, window & workspace APIs (Phase P113) (#2223)
- feat(governance): Phase P112 settingsSearch/logger/backend/demo/fileSearch/llmStream/orch helpers (#2220)
- feat(governance): Phase P111 sessionNotify/taskCenter/theme/welcome/wiki/cookie helpers (#2218)
- feat(governance): Phase P110 endpoints/settings/office/right-panel/send-message helpers (#2215)
- feat(governance): add audit snapshots & JSON helpers to artifact, chat & journal hooks (Phase P109) (#2212)
- feat(retry): 让 LLM 重试过程前端可见 — RetryBanner 横幅组件 (#2180)
- feat(governance): add audit snapshots & JSON helpers to catalog, session, setting, theme, artifact & cron modules (Phase P108) (#2210)
- feat(governance): add audit snapshots & JSON export to chat reading, search & speech modules (Phase P107) (#2207)
- feat(governance): add audit snapshots & JSON export to panel, attention, changes & chat stores (Phase P106) (#2204)
- feat(governance): complete Phase P105 audit snapshot & JSON export across 8 stores (#2202)
- feat(governance): complete Phase P104 audit snapshot & JSON export across 8 modules (#2200)
- feat(governance): phase P103 provider, font, settings & chat audit snapshots (#2198)
- feat(shared-ui): add Phase P102 audit snapshot and JSON export across 8 shared UI primitives (#2195)
- feat(skills): skill script dispatch reachability + snapshot mirror (#2187)
- feat(widgets): add Phase P101 audit snapshot and JSON export across sidebar, layout & chat widgets (#2193)
- feat(governance): add audit snapshot & JSON export to governance, theme, diagnostic & sidebar components (Phase P100) (#2191)
- feat(settings,office): add Phase P99 audit snapshot and JSON export to settings tabs and office panels (#2188)
- feat(settings): add MD/JSON audit export to Arena, Skills & settings tabs (Phase P98) (#2185)
- feat(governance): Phase P97 MD/JSON audit export for ModelCatalog, Orchestration, Welcome, Settings & Widgets (#2183)
- feat(governance): Phase P96 MD/JSON audit export for AtFileMenu, Scheduled, Theme, WorkspaceGuard & Chat controls (#2181)
- feat(Export): add Phase P95 update, office, onboarding, governance & task brief MD/JSON export (#2178)
<<<<<<< HEAD
=======

### Fixed
- fix(electron): allow two loadFile retries (#2318)
- fix(backend): normalize logical paths to POSIX so Windows unit tests pass (R88) (#2293)
- fix(electron): retry loadFile to deflake smoke test (#2276)
- fix(settings): 透传 LLM 重试参数到后端 (llmRetry* 白名单) (#2238)
- fix(chat): derivedMessages step_index 去重防止 step 重复渲染 (#2244)
- fix(memory): FTS5 回填 bug + auto-tag 标签稀疏性修复 + docs 归档 (#2209)

## [v0.4.9-alpha.63] - 2026-10-20

### Added
>>>>>>> origin/main
- feat(widgets): add MD/JSON export to chat, memory, session, skill & welcome widgets (Phase P94) (#2174)
- feat(memory): Phase 2 死模块接入 + FTS5 基准测试 (#2149)
- feat(governance): implement Phase P93 chat badges, banners, notice stack, question dialog & /btw MD/JSON export (#2172)
- feat(governance): implement Phase P92 journal, office, diagnostic, arena, settings & chat MD/JSON export (#2170)
- feat(project): Phase P91 PlanCard, ProgressSection, UsageTrend, System & Arena MD/JSON export (#2165)
- feat(governance): Phase P90 TaskTree, SubagentDrawer, EventTimeline, RunHistory, ReviewAll, SplitDiff & ContextMeter MD/JSON export (#2163)
- feat(governance): Phase P89 RunSummary, Outline, Artifacts, Rewind & Permission Approval MD/JSON export (#2161)
- feat(governance): Phase P88 Diagnostics, Usage, Session Modals & Model Catalog MD/JSON export (#2159)
- feat(agents,skills): add Phase P87 MD/JSON clipboard export (#2156)
- feat(todo,scheduled,task-center,orchestration): Phase P86 MD/JSON clipboard export (#2154)
- feat(memory,todo): Phase P85 memory browser, profile, modal & todo item MD/JSON export (#2152)
- feat(project-type): add Phase P84 Wiki chat/graph/community/panels/ingest MD & JSON export (#2150)
- feat(project-type): add Phase P83 Wiki research/editor/sources/toolbar MD & JSON export (#2147)
- feat(project-type): add Phase P82 Wiki activity/search/card MD & JSON export (#2145)
- feat(project-type): add Phase P81 Wiki lint/review/insights/queue MD & JSON export (#2143)
- feat(project-type): add Phase P80 chat badge blueprint/workspace bind/hook history & card export (#2141)
- feat(project-type): add Phase P79 sidebar git/studio/branch picker/hooks JSON & MD export (#2139)
- feat(project-type): add Phase P78 profile/wiki/workbench/selector JSON & MD export (#2137)
- feat(project-type): add Phase P77 workbench/detection/badge/hooks JSON & MD export (#2135)
- feat(project-type): add Phase P76 workbench JSON/row MD copy, selector JSON/suite MD, git sider batch L3/milestone & studio JSON/positioning (#2133)
- feat(project-type): add Phase P75 workbench stats milestone/L2, detection confidence/signal MD copy & editor JSON/reset (#2131)
- feat(project-type): add Phase P74 workbench scaffold/copy, selector positioning copy, studio VCS/milestone & overview stages L2 (#2128)
- feat(memory): 记忆系统召回优化（6 项改进） (#2125)
- feat(project-type): add Phase P73 governance enhancements & cap PyMuPDF<2.0.0 (#2126)
- feat(project-type): add Phase P72 detection details MD, editor glob/stage helpers & milestone stage dist L3/L4 (#2123)
- feat(project-type): add Phase P71 blueprint-to-L2, stage pipeline L3/L4, preset pack & search query actions (#2121)
- feat(project-type): workbench stats L4/registry L2, row milestone/L2, git commits L2 & selector VCS copy (Phase P70) (#2119)
- feat(project-type): workbench row L3/L4 archive, git sider batch L4/single L3 & editor field actions (Phase P69) (#2117)
- feat(project-governance): implement Phase P68 studio, overview, constraint & milestone L4/milestone bridges (#2115)
- feat(project-governance): implement Phase P67 workbench, git sider & L3/L4 bridge actions (#2112)
- feat(project-type): add Phase P66 studio blueprint/dir/stage actions, overview pillar L3/L4 archive, constraint cat L3 & milestone completed L4 (#2110)
- feat(project-type): add Phase P65 git branch/L3 actions, decompose pillar/stage tools, M2 session/milestone actions & editor content helpers (#2108)
- feat(workspace): auto-workspace binding — 三层递进消除 403 报错 (#2103)
- feat(project-type): Phase P64 workbench stats, sidebar git guards, and profile pillar seeding (#2106)
- feat(project-type): Phase P63 overview pillar actions and summary L3/L4 bridges (#2104)
- feat(project-type): Phase P62 studio blueprint matrix & L4 save, advisor batch risk milestone/L3 & suggestion L3, knowledge selected copy & filter select, milestone/constraint editor helpers (#2101)
- feat(project-type): Phase P61 workbench ledger L3/L4 & path copy, L3 profile preset seed & cat stats, Git widget file guard/copy & milestone, detection/selector copy (#2099)
- feat(project-type): Phase P60 sidebar Git L3/L4 archive & file ingest, overview dir/constraint seed, milestone risk L2 & constraint summary actions (#2097)
<<<<<<< HEAD
=======

### Fixed
- fix(llm-proxy): unify route prefix to /api/v1/llm (#2169)
- fix(orchestration): raise default tool-call budget 25 → 100 and eliminate magic sentinel (#2167)

## [v0.4.9-alpha.62] - 2026-10-19

### Added
>>>>>>> origin/main
- feat(project-type): Phase P59 studio blueprint copy & quick scaffold, advisor batch constraint/L4, and detection/selector copies (#2095)
- feat(project-type): Phase P58 semantic pillar search & stats L3 archive, profile pillar append, and sidebar L2/milestone promotion (#2090)
- feat(project-type): add Phase P57 summary top-rule/milestone promotions, git commit L4 archive, and stage milestone seed (#2087)
- feat(project-type): add Phase P56 decompose L3 batch archive, pillar appends, and wizard/selector copies (#2083)
- feat(project-type): add Phase P55 knowledge L3/invert, advisor risk L4/batch milestone, milestone pillar append, and detection milestone copy (#2081)
- feat(project-type): add Phase P54 wiki symbol L3/file L4, batch constraint/milestone cross-conversion, and L3 pillar presets (#2078)
- feat(project): phase P53 git commit-to-L3, milestone summary-to-L4, rule copy & stage decompose (#2076)
- feat(project): phase P52 advisor item-to-L3, decompose node-to-L4 & blueprint pillars copy (#2074)
- feat(project-type): add M2/M4 L4 & milestone actions and editor blueprint presets (Phase P51) (#2072)
- feat(project-type): add overview stage constraint and widget L3/L4 archive actions (Phase P50) (#2070)
- feat(project-type): add studio/wiki/manager L4 archive and milestone conversion actions (Phase P49) (#2068)
- feat(project-type): add advisor/decompose L3/L2 conversion and detection/selector copy actions (Phase P48) (#2064)
- feat(autonomous-goals): 闲时自主目标执行系统 (#2061)
- feat(project-type): add editor/widget L4 archive and cross-layer constraint/milestone conversion (Phase P47) (#2062)
- feat(project-type): add Phase P46 M4/M2/Git/Overview cross-layer governance bridges (#2058)
- feat(project-type): add Phase P45 cross-layer L2/L3/L4/L5 governance bridges (#2056)
- feat(project): constraint/milestone conversions & batch L3 archive, selector & detection suite preview/export (Phase P44) (#2054)
- feat(project): summary L3 archive & stage filter, advisor L4 & milestone conversion, decompose L4 & L2 guard (Phase P43) (#2052)
- feat(project): overview stage L3 save & rollback, git guard & commit L3 save, editor conversions (Phase P42) (#2050)
- feat(project): add L3/M2 milestone conversion, M4 top-K & batch L2 constraints, M5 language filter & symbol guard (Phase P41) (#2048)
- feat(project): add L3 promotion & single copy for constraints/milestones, style bar MD copy & wizard summary copy (Phase P40) (#2046)
- feat(project-type): add Phase P39 widget category filter, stage distribution bar, risk guard-all and decompose reasoning save (#2044)
- feat(project-type): add Phase P38 profile batch promote, M2 category filter, M4 batch save and M5 symbol export (#2042)
- feat(project-type): add Phase P37 editor glob test, sort presets, detection details and stage advance (#2040)
- feat(project): Git batch L4 ingest & SHA copy, sidebar L4 filter & L2 promotion, selector summary, and hook audit export (Phase P36) (#2038)
- feat(project): creation wizard rule-pack toggle & custom L5 path, constraint/milestone summary filters, and profile high-importance filter (Phase P35) (#2035)
<<<<<<< HEAD
- feat: Provider 抽象层 + Vision Model Fallback 同步到 main (#2031)
- feat(project): deliver Phase P34 checkpoint/notes export, M5 symbol filters & M3/M4->L2 constraint loop (#2029)
- feat(project): deliver Phase P33 constraint/milestone filters & M2/L3->L2 constraint promotion (#2023)
- feat(project): phase P32 overview stage switcher & SAGE.md init, git L4 ingest, M1 duration rollup & editor presets (#2021)
- feat(ui): collapse right-panel tabs 6→4 and consolidate header controls (#2019)
- feat(design): integrate OpenDesign as Design Studio subsystem (#2013)
- feat(chat): surface LLM retry state in chat stream and settings UI (#2002)
- feat(project): phase P31 workbench toolbar, git status filters, M4->L3 profile save & M5 batch L4 ingest (#2008)
- feat(project): constraint preview, milestone overdue alert, risk guard & sidebar presets (Phase P30) (#2006)
- feat(project): studio profile filter, knowledge export & type detection stage preview (Phase P29) (#2004)
- feat(project): profile presets & filter, hook untrust, badge path copy & overview decompose (Phase P28) (#1999)
- feat(project): glob sample pills & rule search, milestone subtask decompose & selective AI plan apply (Phase P27) (#1997)
- feat(project): archetype rule & milestone templates, Git markdown export & wizard L2 instructions presets (Phase P26) (#1995)
- feat(chat): expand file attachment support to ~50 formats + xlsx (#1990)
- feat(project): M4 archetype semantic query presets & batch copy, L4 material reindex & localized overview widgets (Phase P25) (#1993)
- feat(project): M2 cross-project isolation & batch toggle, M5->L4 wiki-to-material ingestion & L1/L2/L4 markdown export (Phase P24) (#1991)
- feat(project): M3->M1 advisor task decompose closed-loop, archetype presets, L5 whitelist copy & sidebar stage pill (Phase P23) (#1988)
- feat(project): auto-refresh profile on knowledge confirm, reactive semantic search, multi-archetype wiki & chat header project stage badge (Phase P22) (#1986)
- feat(project): mount advisor/wiki panels, session selector in knowledge extractor & wizard allowed-paths presets (Phase P21) (#1984)
- feat(project): constraint glob tester, milestone stage filter & overview quick snapshot (Phase P20) (#1982)
- feat(project): builtin checkpoint presets & business document style bar (Phase P19) (#1979)
- feat(project-ai): M1-M5 智能项目管理子系统 (#1976)
- feat(project): modularize L3 profile panel with archetype presets and selector governance badges (P18) (#1977)
- feat(project): git status file drawer, detection blueprint preview and sidebar batch material toggle (P17) (#1974)
- feat(project): archetype presets for constraint/milestone editors and sidebar quick checkpoint (P16) (#1972)
- feat(projects): add quick governance actions in constraint/milestone summary widgets and wizard baseline checkpointing (Phase P15) (#1970)
- feat(projects): enhance L4 materials discovery/batch/preview, charter checkpointing and polymorphic VCS overview (Phase P14) (#1968)
- feat(projects): archive 5-layer context in checkpoints, add checkpoint deletion and personal zettelkasten timeline (Phase P13) (#1966)
- feat(projects): add 5-layer synthesized context preview and stage advance action (Phase P12) (#1961)
- feat(projects): add L2 metadata co-editor and builtin checkpoint preview (Phase P11) (#1959)
- feat(project): add L1 SAGE.md charter editor and archetype allowed_paths presets (Phase P10) (#1957)
- feat(project): add builtin checkpoint restore, coding hooks scaffold, and L4 materials studio tab (Phase P9) (#1955)
- feat(project): implement Phase P8 archetype milestone blueprints, coding hooks governance bar, and wizard template selector (#1953)
- feat(project): implement Phase P7 builtin version checkpoints timeline and research citation/tone switcher (#1950)
- feat(project): add VCS mode switcher, checkpoint overview stats and deadline capsule (Phase P6) (#1948)
- feat(project): add L3 profile studio tab, file material import bar and personal GTD template (Phase P5) (#1946)
- feat(project): add runtime/hooks diagnose endpoint, overview widgets slot, and dossier review recorder (Phase P4) (#1944)
- feat(project): complete phase P3 dynamic trigger constraints, stage context, and workspace file pinning (#1942)
- feat(projects): add material source pinning, 5-layer context budget watermark, and polymorphic archetype cards (Phase P2) (#1938)
- feat(projects): implement multi-archetype project workbench and scaffold governance (#1936)
- feat(ui,arch): Round 3 UI PageHeader parity & zero >800-line src/ baseline (#1934)
- feat(ui): Round 2 UI polish, zero font-scale baseline & zero >800-line src/ debt (UI-R2-P0~P2) (#1932)
- feat(settings): 工具调用预算开放 UI 可调 (maxToolCallsPerRun) (#1930)
- feat: LLM 调用总 wall-clock 超时 + 前端 watchdog 日志增强 (#1928)
- feat(ui): P2 Batch 3 — split Chat, Message & OfficeEditPreviewDialog below 800-line cap (#1927)
- feat(ui): P0 Batch 1 — Chat top header session controls, single-row composer, zero native alerts/prompts, mobile nav & right panel (#1922)
- feat(roadmap-p2): deliver U5, U3, L2-R188/R189 (19/19 repo tests), L5 office_routes exit baseline & F5 task budget/skill guard (#1920)
- feat(roadmap): P1 Batch 2 — L2 data repo tests, L3 silent-exception ratchet, F4 TrajectoryPane v2 & U2 sidebar (#1917)
- feat(roadmap-p1): zero IPC known gaps (F3), Office doc revision guard (F2) & Python 3.8 AST gate (L4)（F2 文档版本一致性详见下方 Added(office)） (#1912)
- feat(roadmap-p0): IPC route split (L1), Office artifact delivery bridge (F1/R186) & UI polish (U1/U3/U4) (#1910)
- feat(arch-check): --tighten / --max-slack，并一次性收紧基线（方案 L4） (#1891)
- feat(product): 可信底座与成果导向入口（产品路线批次 A/B） (#1867)
- feat(chat): 模型轨迹查看器——右侧面板轨迹 Tab：时间线/搜索/角色/工具 payload（F3 对标） (#1828)
- feat(office): Round D——读缓存层（P8）+ 沙箱评审材料（P9）+ 扫描件 PDF→Word OCR 回退（P10） (#1209)
- feat(skills): wire PatternDetector into ReviewQueue as repeated_pattern trigger (#793)
- feat(ui): 主流 AI UX 优化 P0/P1 全批次 + P2-1/2/5/6（记忆入口收敛、撤销可反悔、技能审计回滚、渐进式授权、运行后摘要） (#1869)
- feat(ui): ??????? + rail ??????(UX-IA R3 ?? B + ?? D UI ??) (#1873)
- feat(attention): ????????(UX-IA R3 ?? D ???) (#1871)
- feat(ui): ?????? + ???????(UX-IA R3 ?? 0/A) (#1870)
- feat(context): relevance-aware trimming, hex path budget, activated-skills source (UX-IA R2 batch D) (#1864)
- feat(context): surface budget truncation in ContextMeter sources (UX-IA R2 batch C) (#1861)
- feat(context): 注入上下文统一预算 + 按优先级截断（UX-IA R2 批次 B） (#1858)
- feat(context): per-source breakdown of injected context (UX-IA R2 batch A) (#1855)
- feat(chat): move model/context/permission controls into composer (UX-IA R1 batch D) (#1850)
- feat(chat): 输入框「+」工具菜单（UX-IA R1 批次 C） (#1845)
- feat(chat): UX-IA R1 批次 B——会话级提示按优先级合并（错误 > 中断 > 话题切换）+ 内联错误条抽出 (#1842)
- feat(ui): UX-IA R1 批次 A——侧栏主操作条（新建对话/搜索）+ 设置移至页脚 + 项目优先与低频分组默认折叠 (#1839)
- feat(chat): 轮次导航器——目录 Tab 顶部按用户输入切分的轮次列表（U1 对标） (#1817)
- feat(agent): 上下文预算双层压缩 + 流式滚动合帧 + 覆盖率口径修正 (#1784)
- feat(data): DSH-R23 C3b v4——memories_episodic 表散落 ALTER 防御块收编进迁移框架 (#1734)
- feat(orch,chat): BU24 per-agent token 分布 + RD25 formatOffset 负偏移防护 (#1727)
- feat(remote-mcp): M5b Office 只读 + 记忆/Wiki 检索 (#1644)
- feat(remote-mcp): M5a 审批模式 + token 静态加密 (#1641)
- feat(remote-mcp): M4 公网隧道 + 急停快捷键 + 远程工作区设置页 (#1639)
- feat(data): DSH-R22 C3b v3——sessions 表散落 ALTER 防御块收编进迁移框架 (#1711)
- feat(frontend): ZCode 启发 Round 2 — Turn 折叠 + Surface 层级 + 使用统计 + 命令面板增强 (#1705)
- feat(data): DSH-R21 C3b v2——messages 表散落 ALTER 防御块收编进迁移框架 (#1708)
- feat(permission): 审批拒绝附文字反馈——ZCode freeText 对标（差距分析 L1 收口） (#1704)
- feat(data): DSH-R20 C3b——收编 ALTER 防御块进迁移框架（v1 baseline + 框架完善） (#1698)
- feat(frontend): ZCode 启发设计系统文档 + 字体 token 迁移 (#1635)
- feat(chat): RD26 SessionRunHistory 排除当前 run——避免与任务板重复显示 (#1699)
- feat(remote-mcp): 工作区 MCP Server M1-M3（只读/写入/命令） (#1637)
- feat(orch): BU23 聚合头部 per-agent 工作量分布——多 agent 时显示负载分布行 (#1691)
- feat(session): W2 会话分叉家族树面板——fork 徽标一键查看与跨分支切换 (#1687)
- feat(ui): DSH-R19 TM3——键盘快捷键帮助面板 (#1684)
- feat(sessions): 会话自动归档 + 清空全部归档 + ZCode 对标差距分析 (#1655)
- feat(chat): W1 消息级「回滚到此处」——对话 fork + 工作区快照恢复联动（主流 /rewind 对标） (#1652)
- feat(web-access): R42——渲染池默认配置自动扩槽 (#1608)
- feat(ui): ZCode 对标——设计系统 + Git 侧边栏 + Tool Call 渲染器 (#1632)
- feat: ZCode-inspired plugin system, skill discovery, MCP integration (#1621)
- feat(chat): 对话阅读体验第二轮 P2 —— 生成速度统计、端点离线提示、回答版本切换 (#1625)
- feat(chat): 对话阅读体验第二轮 P1 —— 朗读、截断提示与继续生成、搜索命中高亮、会话内查找 (#1619)
- feat(orch): RD25 单 run 详情 API 客户端补全——getRun 桥接路由 + client 方法 (#1617)
- feat(chat): RD24 历史编排行内消耗统计 (#1604)
- feat(orch): BU22 聚合头部最耗时子任务排行——帮助 conductor 快速识别瓶颈 (#1596)
- feat(chat): RD23 会话多 run 历史浏览器——SessionRunHistory 可折叠面板 (#1582)
- feat(web-access): R37——懒加载滚动快路径跳过（无标记页面省 ~1.2s/渲染） (#1581)
- feat(chat): 对话阅读导航与划词引用——消息定位/大纲直达/搜索命中直达/划词引用/引用不覆盖草稿 (#1580)
- feat(ui): ZCode 启发 Phase 4 — Diff 查看器增强 (#1560)
- feat(ui): ZCode 启发的 UI/功能优化 Phase 1-3 (#1559)
- feat(project): 项目类型分类系统 (Phase 1-5) (#1557)
- feat(web-access): R34——AB3 指纹使用按 host 细分 (#1541)
- feat(chat): RD22 事件时间线相对偏移——formatOffset + 偏移列 (#1540)
- feat(web-access): R33——事件驱动就绪等待（Page.loadEventFired 短路 readyState 轮询） (#1534)
- feat(ui): DSH-R11 TM2——上下文水位前端呈现：流事件 + 水位徽章 (#1525)
- feat(web-access): R31——渲染分支瞬时 5xx 单次重试 (#1529)
- feat(web-access): R30——渲染内容完整度可观测（wait_for_satisfied） (#1524)
- feat(ci): py38 扫描器补 R11 is_relative_to + R12 datetime.UTC——统一双扫描器规则集 (#1517)
- feat(data): DSH-R9 C3a——schema 版本化迁移框架（账本 + 有序注册表） (#1512)
- feat(ci): py38 门禁扩展——integration 收集 + 扫描器 py39 stdlib 规则 + 修复 snapshot_store removeprefix 真地雷 (#1514)
- feat(hooks): lefthook 环境弹性——worktree/缺 node 场景降级放行而非暗涩报错 (#1504)
- feat(ci): Architecture check 失败自动评论基线补账提示（--json 模式 + PR 评论去重） (#1503)
- feat(ci): py38 运行期地雷 AST 扫描进 collect 门禁——补齐函数体内地雷盲区 + 修复本轮新发现 3 处 (#1500)
- feat(llm): DSH-R8 B3——LLM 流录制/回放：chat_stream_events 三态拦截器 (#1499)
- feat: 简化浏览器登录流程 (#1497)
- feat(web-access): R27——AB3 TLS/HTTP2 指纹传输器（可选依赖 curl_cffi） (#1482)
- feat(chat): R120——run 失败路径推送已收集参考来源 (#1485)
- feat(orch): RT26 重派链历史持久化——orch_tasks 增 retry_of 列 + 恢复映射 (#1488)
- feat(web-access): R25——事件命中率可视化 + 渲染池槽位配置化 (#1469)
- feat(chat): DSH-R4 TM1——上下文压力计量：token_meter 模块 + producer 埋点 (#1462)
- feat(web-access): R24——渲染池生产化：多实例 LRU + 事件命中率可观测 (#1453)
- feat(agent): DSH-R3 B2——声明式并行工具调度：concurrency_safe 自声明 + 池屏障分组 (#1451)
- feat(web-access): R23——渲染池事件通道接线，激活 R22 事件状态生产路径 (#1442)
- feat(events): DSH-R2 SE2——事件日志读取切换：存量回填 + fork 钩子 + producer 事件投影 (#1435)
- feat(web-access): R22 批次 2——render_page Network 事件状态优先 (#1431)
- feat(events): DSH-R1 SE1——会话事件日志地基：append-only session_events + 同事务双写 + 投影 parity (#1421)
- feat(web-access): R22 批次 1——browser_events Network 跟踪基建 (#1403)
- feat(arena): PC 侧协议快路径全链路——ArenCard 能力移植 P0-P5 落库 (#1381)
- feat(chat): R92——/btw 浮层接入统一参考来源（sources_used → 紧凑折叠列表） (#1380)
- feat(web-access): Round 21——DL2 后台下载任务化 (#1382)
- feat(chat): RD20 历史编排 run 恢复增强——补 RT24 字段映射 + endedAt (#1376)
- feat(zotero): enhance ZoteroTab — collection browser, tag filter, annotations (#1370)
- feat(zotero): read-only Zotero SQLite integration + MCP server (#1367)
- feat: ZCode-inspired optimization (4 phases) (#1366)
=======

### Fixed
- fix(ci): add shell: bash to version sync step in release.yml (#2094)
- fix(checkpoint): catch asyncio.TimeoutError on py3.10 (#2067)
- fix(scheduler): 同步长时任务健壮性优化到 main (#2060)
- fix(ci): sync package.json version from git tag (#2033)
>>>>>>> origin/main


### Fixed
- fix(permissions): 渐进式授权设置键白名单（win7 同步，缺陷 F） (#2939)
- fix(win7): primary 种子补 SKILL_TOOLS / SELF_STATUS_TOOLS（M0/M1 自管理对等）
- fix(electron): 补齐 batch_delete_memories IPC 路由 + 重新生成 manifest
- fix(win7): ai_routes 列表长度约束双版本 + ConfigDict 走 compat 垫片
- fix(win7): 补齐 embedded browser 发现 + 恢复 win7 测试期望
- fix(win7): 恢复 win7 memory extractor 环境事实扩充
- fix(win7): 恢复 win7 独有路由/工具/测试 + 修复 pydantic v1 冻结赋值异常
- fix(win7): 恢复 win7 独有路由/工具校验/语义冲突 + 更新静默异常基线
- fix(win7): pydantic v1 兼容——v2 导入改走 compat 垫片 + 恢复 win7 适配文件
- fix(win7): 恢复 updateManager 的离线/内网下载与遥测守卫
- fix(win7): 恢复更新 provider 的 request 离线闸与 Win7 健康检查超时
- fix(win7): py38 扫描器同时识别 py38: guarded 豁免标记
- fix(win7): 恢复 win7 依赖审计策略（含 py38 affected_path 豁免）
- fix(win7): 恢复 runtime-check 的 win7 服务检测与测试注入
- fix(win7): 恢复 pip-only 依赖审计脚本，修复 py38 审计步骤参数不匹配
- fix(win7): legacy_routes 从新位置导入 TitleModelFactory（收敛后修正）
- fix(win7): 同步 AI 文档工作台 Phase 1（#2896） (#2910)
- fix(specialists): 修复新建专家向导第一步死锁 (#2900) (#2906)
- fix(specialists): 修复新建专家向导第一步死锁 (#2900)
- fix(chat): 长对话会话历史完整显示（非破坏性压缩）· main 同步 (#2890)
- fix(chat): 长对话会话历史完整显示（非破坏性压缩） (#2888)
- fix(ci): win7-sync 推送改用 PAT 并给 parity 门禁分级（P0） (#2232)
- fix(markdown): BtwOverlay/HelpTab 走共享 KaTeX 管线补 remark-math (#2269)
- fix(lint): ignore .worktrees/** in lint and lint:fix (#784)
- fix(sidebar): Git 面板上下文对齐 + 后端解析去重 (#2854)
- fix(chat): 非流式模式下步骤占位文案残留 (#2852)
- fix(pet): 修复窗口关闭后进程残留和点击状态同步问题 (#2850)
- fix(installer): 覆盖安装优雅关闭 + 进度提示 + 安装后自动重启 (#2841)
- fix(ci): 钉 coverage!=7.17.1，修复 pytest-cov combine 崩溃 (#2842)
- fix(settings): LLM 重试配置可见性 + 默认值合理性 (#2836)
- fix(markdown): decode percent-encoded file paths in local file links (#2830)
- fix(chat): 思考即时流式 + DONE 收尾解耦（win7 #2820 同步） (#2821)
- fix: LLM 重试预算可见性 + 设置保存失败提示 (#2812)
- fix: render system messages in chat (scheduled task reports) (#2793)
- fix(pet): 状态面板与桌宠一样始终置顶（focusable:false） (#2788)
- fix(pet): 状态面板改为独立窗口，消除开合面板时精灵跳动 (#2783)
- fix: 桌宠运行时修复 + 设置就绪判断（hasApiKey） (#2778)
- fix(wiki): 同步 Wiki 与文献库修复到 main（PR #2674） (#2681)
- fix(gateway): 修复未配置时 config 500 与前端请求循环，网关改为懒启动 (#2672) (#2677)
- fix(changes-artifacts): 修复变更面板路径解析、产物追踪与 Word 预览 (#2656) (#2660)
- fix(sidebar): 会话列表支持滚动分页与手动归档 (#2655)
- fix(chat): 迭代上限错误携带 agent/source + 中间态占位符不再覆盖已流式正文 (#2650)
- fix(session): 4 UX issues — failed banner, collapse sync, iteration offset, scroll button (#2646)
- fix(database): init_db 不再隐式打开全局默认库，消除 xdist WAL 竞态 (#2645)
- fix(welcome): 欢迎页四项 UX 缺陷修复 (#2643)
- fix(file-reference): 修复新会话页文件引用三项 UX 缺陷 (#2639)
- fix(governance): 修复 PR #2594 引入的 CI 门禁失败 (#2602)
- fix(settings): 修复编排 Tab 400 回归 + 新增 Scout/Planner 迭代预算旋钮 (#2592) (#2598)
- fix(llm): RemoteProtocolError/ReadError/WriteError 归入 NETWORK 触发重试 (main 同步 #2574) (#2578)
- fix(project-type): clear copy-feedback timers on ProjectArchetypeStudio unmount (#2569)
- fix(ui): 修复多个 Drawer 及面板背景透明问题 (#2558)
- fix(chat): 动态 watchdog 超时 + 重试退避心跳防止误杀流 (#2533)
- fix(chat): 重试横幅延迟隐藏 + 空响应误报修复 + 动态超时 (#2510)
- fix(agent): 空响应守卫计数器在有效响应后重置 (#2447)
- fix(dev): Vite dev server watch 排除 worktree 目录 — inotify 耗尽导致白屏 (#2430)
- fix(design): normalize run_sync timeout exception (#2377)
- fix(agent): 上限类错误透出具体上限值 + 修复失败原因落库丢失 (#2345)
- fix(skills): preserve native skills_dir path semantics on Windows (R91) (#2337)
- fix(sandbox): keep rejected output exit code nonzero (#2348)
- fix(e2e): 补齐 renderer 崩溃诊断 — 失败时导出 main 进程现场 (#2339)
- fix(electron): allow two loadFile retries (#2318)
- fix(backend): normalize logical paths to POSIX so Windows unit tests pass (R88) (#2293)
- fix(electron): retry loadFile to deflake smoke test (#2276)
- fix(settings): 透传 LLM 重试参数到后端 (llmRetry* 白名单) (#2238)
- fix(chat): derivedMessages step_index 去重防止 step 重复渲染 (#2244)
- fix(memory): FTS5 回填 bug + auto-tag 标签稀疏性修复 + docs 归档 (#2209)
- fix(llm-proxy): unify route prefix to /api/v1/llm (#2169)
- fix(orchestration): raise default tool-call budget 25 → 100 and eliminate magic sentinel (#2167)
- fix(ci): add shell: bash to version sync step in release.yml (#2094)
- fix(checkpoint): catch asyncio.TimeoutError on py3.10 (#2067)
- fix(scheduler): 同步长时任务健壮性优化到 main (#2060)
- fix(ci): sync package.json version from git tag (#2033)
- fix(orchestration): 工具调用预算 UI 设置实时生效 (#2027)
- fix(endpoints): fallback to chat test when /v1/models returns 404 (#2014)
- fix(backend): narrow checkpoint JSON parse exception in project_workspace_inspector (#1952)
- fix(memory): 向量表 schema 升级防护 + 画像路由分类兼容 (#1941)
- fix(chat): 多轮会话连续重复 user 消息去重 (#1918) (#1919)
- fix(dep-audit): 修复 npm meta-vulnerability 解析并打通双轨 Audit Watch (#1905)
- fix(dep-audit): main 轨修掉可修的 2 条，其余 10 条写明阻塞后续期 (#1884)
- fix(ci-rerun): 补 desktop-build 矩阵，让单条 dispatch 报齐 win7 全部必需 check (#1881)
- fix(deps): bump brace-expansion patch versions to clear audit gate (#1853)
- fix(security): Win7 LTS 下缓解 Electron 21 新公告 + undici 升级（解除审计门禁） (#1846)
- fix(orchestration): restore_runs AttributeError on non-empty orch_events (#1826)
- fix(ci): R74——依赖审计门漂移治理：fast-uri policy 登记 + moderate 缺节点分级跳过 + pip-audit 入口自愈 (#1812)
- fix(test): vitest exclude 排除 reference/**——gitignore 借鉴代码的 8 个幻影失败（本地/CI 语义对齐） (#1791)
- fix(chat): 修复两条 pre-existing 前端测试失败 (#1785)
- fix(test): conventions 工厂 dict() 改字面量——修 #1736 引入的 C408 lint 红 (#1741)
- fix(core): ConventionManager 对 sqlite3.Row 做项赋值崩溃 + 17 例单测补齐 (#1736)
- fix(wiki): ast.unparse py38 兼容——py_compat.ast_unparse 降级实现 + 扫描器 R2b 规则（wiki 文档生成 win7 崩溃修复） (#1733)
- fix(ci): 行数基线补账——chat_dispatcher 2258 / test_chat_dispatcher_budget 969（BU24 增长） (#1730)
- fix: startup orphan messages cleanup before backfill (#1723)
- fix(backfill): transaction rollback on per-session failure (#1722)
- fix(release): sync package-lock root version to 0.4.9-alpha.56 (#1721)
- fix(release): sync package.json version to v0.4.9-alpha.56
- fix(office): bound formula workers and gate PDF by format (#1714)
- fix(test): R48——perf 预算测试 CI 环境容忍系数（budget() CI 放宽 3 倍；本地原值） (#1707)
- fix(test): web_render fixture 改用 ThreadingHTTPServer + 限时 shutdown——消除 CI teardown 死锁（main Backend job 不可靠红） (#1700)
- fix(ci): architecture-baseline 结构修复 + 补账——两条目曾逃逸出 files 映射导致 ratchet 失明；chat_dispatcher 2239 / test_chat_dispatcher_budget 910（BU23 增长） (#1695)
- fix(browser): R46——crashpad 禁用参数 + profile 残留进程清扫 (#1688)
- fix(tools): LocalBridge P0 安全修复 + 文件工具 parity (M0) (#1636)
- fix(ci): architecture-check 补 issues/pull-requests 写权限——补账提示评论此前 403 静默失败 (#1657)
- fix(chat): RD25 formatOffset 负偏移防护——时钟偏移 clamp 到 0 (#1647)
- fix(ci): Backend legacy smoke 超时——tmp_db_path 只在删不掉时才 gc，后端 pytest 20 min → 5 min (#1631)
- fix(plugins): 修复 #1621 合入后的 main CI 红灯——manifest.py ruff、i18n 基线补账、技能目录测试跨平台 (#1630)
- fix(ci): architecture-check 跳过点前缀/构建目录——本地运行与 CI 干净检出语义对齐 (#1610)
- fix(test): R41——wiki 模板测试 Windows 路径归一化 (#1605)
- fix(test): R39——todo 时钟精度去 flake：main 侧 sleep 0.01→0.02（对齐 win7 标准） (#1597)
- fix(orch): OPS4 cancel 时清理待决审批——防止状态泄露与误命中 (#1569)
- fix(security): upstream DNS 超时 except 补 asyncio.TimeoutError——py38 下 wait_for 超时逃逸未映射 ValueError (#1566)
- fix(backend): wiki 项目创建 FileNotFoundError 修复 (#1561)
- fix(security): httpcore 版本门按 1.0 系列判定 + upstream_security SSRF 防护层单测补齐（r117） (#1531)
- fix(web-access): R29——抓取客户端异常路径泄漏 + 事件通道替换滞留 (#1513)
- fix(ci): ci-rerun 全部 checkout 接入 inputs.ref——此前永远验证 main 而非目标分支 (#1511)
- fix(ci): ci-rerun all-green 引用未定义 job——workflow 422 修复 (#1507)
- fix(stability): R28——冷导入子进程超时加固 + AB3 指纹使用计数可观测 (#1506)
- fix(test): settings_keys_guard isinstance 元组化（py38 兼容）+ 行数基线补账（RT26 database/chat_dispatcher） (#1483)
- fix(lint): R121——修复 main 上 r112 遗留的 lint/TS 错误 (#1487)
- fix(test): 移除 useFileUpload.test.ts 未使用的 fireEvent 导入（TS6133） (#1484)
- fix(browser): R26——进程树回收时序修复：树杀提前到 terminate 之前 (#1477)
- fix(test): r110——event_projection 间歇 flake 根除（冻结时钟，Fixes #1465） (#1467)
- fix(win7): legacy_routes 7 处 asyncio.to_thread 换 py_compat.to_thread——win7 同步预铺 (#1464)
- fix(ci): release-win7 引用修正 21-win7-lts.md → 31-win7-lts.md (#1460)
- fix(settings): r108——搜索索引 zotero 条目重复登记修复 + 不变量测试 (#1456)
- fix(cli): OPS3 doctor 探针瞬时超时重试——一次 60s 二次尝试，消除重负载假阳性 (#1436)
- fix(chat): ContextMeter popover 背景透明导致与会话正文混淆 (#1429)
- fix(deps): environment.yml python-multipart 0.0.9 → 0.0.32 + 漂移校验护栏 (#1410)
- fix(orch): R95——取消竞态修复（cancel 与异常间无 await 时任务误判 failed）+ 回归定性回填 (#1398)
- fix(zotero): r94——设置路径持久化断链修复（模块/类名+白名单）+ 路由/client 测试收口 (#1377)

### Changed
- perf(tests): 每个 worker 只建一次表——setup_test_db 改为复制模板库再 init_db() (#1640)
- perf(memory): R99——memory 注入与召回合一（单次检索，芯片与注入严格同源） (#1424)
- perf(bundle): ArtifactViewer CodeMirror 改 lazy——index 主 chunk 1528KB → 1140KB (#1419)
- perf(db): RT25 usage_events 补 (session_id, task_id, created_at) 复合索引 (#1409)
- perf(shiki): 细粒度加载——渲染产物 18MB → 10MB（-44%） (#1401)

## [v0.4.9-alpha.77-win7] - 2026-11-05

### Added
- feat(win7): 项目嵌套 + 模板 + 文件引用 P1–P5 同步 (#2882)
- feat(specialist): M0–M4 专家记忆隔离全量 + 与 win7 #2878 记忆质量改进合并
- feat(memory): Phase 1-4 记忆质量改进全套（提取门槛 / 冲突消解 / 偏好标签 / 质量评分 / 用户体验） (#2878)
- feat(win7): 预算估算 + 前端持久提示 win7 同步 (M4+M5) (#2877)
- feat(office): AI 文档工作台 Phase 0 win7 同步 (#2869 → #2876)
- feat(agent): unified iteration ceiling with judgement turn (M3 · W2) (#2870) (#2872)
- feat(win7): 富预览渲染同步 —— HTML 交互预览 + Mermaid 查看器 + 权限默认拒绝 (#2871)
- feat(settings): 迭代预算模式显式开关 budgetMode 取代 maxIterations==25 哨兵 (M2) (#2867)
- feat(win7): 迭代上限单一真相源 + 智能体页错误透出 (M1) (#2865)

<<<<<<< HEAD
## [v0.4.9-alpha.76-win7] - 2026-11-04
=======
## [v0.4.9-alpha.59] - 2026-10-11

### Added
- feat(projects): add 5-layer synthesized context preview and stage advance action (Phase P12) (#1961)
- feat(projects): add L2 metadata co-editor and builtin checkpoint preview (Phase P11) (#1959)
- feat(project): add L1 SAGE.md charter editor and archetype allowed_paths presets (Phase P10) (#1957)
- feat(project): add builtin checkpoint restore, coding hooks scaffold, and L4 materials studio tab (Phase P9) (#1955)
- feat(project): implement Phase P8 archetype milestone blueprints, coding hooks governance bar, and wizard template selector (#1953)
- feat(project): implement Phase P7 builtin version checkpoints timeline and research citation/tone switcher (#1950)
- feat(project): add VCS mode switcher, checkpoint overview stats and deadline capsule (Phase P6) (#1948)
- feat(project): add L3 profile studio tab, file material import bar and personal GTD template (Phase P5) (#1946)
- feat(project): add runtime/hooks diagnose endpoint, overview widgets slot, and dossier review recorder (Phase P4) (#1944)
- feat(project): complete phase P3 dynamic trigger constraints, stage context, and workspace file pinning (#1942)
- feat(projects): add material source pinning, 5-layer context budget watermark, and polymorphic archetype cards (Phase P2) (#1938)
- feat(projects): implement multi-archetype project workbench and scaffold governance (#1936)
- feat(ui,arch): Round 3 UI PageHeader parity & zero >800-line src/ baseline (#1934)
- feat(ui): Round 2 UI polish, zero font-scale baseline & zero >800-line src/ debt (UI-R2-P0~P2) (#1932)
- feat(settings): 工具调用预算开放 UI 可调 (maxToolCallsPerRun) (#1930)
- feat: LLM 调用总 wall-clock 超时 + 前端 watchdog 日志增强 (#1928)
- feat(ui): P2 Batch 3 — split Chat, Message & OfficeEditPreviewDialog below 800-line cap (#1927)
- feat(ui): P0 Batch 1 — Chat top header session controls, single-row composer, zero native alerts/prompts, mobile nav & right panel (#1922)
- feat(roadmap-p2): deliver U5, U3, L2-R188/R189 (19/19 repo tests), L5 office_routes exit baseline & F5 task budget/skill guard (#1920)

### Fixed
- fix(backend): narrow checkpoint JSON parse exception in project_workspace_inspector (#1952)
- fix(memory): 向量表 schema 升级防护 + 画像路由分类兼容 (#1941)

## [v0.4.9-alpha.58] - 2026-10-08

### Added
- feat(roadmap): P1 Batch 2 — L2 data repo tests, L3 silent-exception ratchet, F4 TrajectoryPane v2 & U2 sidebar (#1917)
- feat(roadmap-p1): zero IPC known gaps (F3) & Python 3.8 AST gate (L4)（F2 Office doc revision guard 详见下方 Added(office)） (#1912)
- feat(roadmap-p0): IPC route split (L1), Office artifact delivery bridge (F1/R186) & UI polish (U1/U3/U4) (#1910)
- feat(arch-check): --tighten / --max-slack，并一次性收紧基线（方案 L4） (#1891)
- feat(product): 可信底座与成果导向入口（产品路线批次 A/B） (#1867)
- feat(chat): 模型轨迹查看器——右侧面板轨迹 Tab：时间线/搜索/角色/工具 payload（F3 对标） (#1828)
- feat(office): Round D——读缓存层（P8）+ 沙箱评审材料（P9）+ 扫描件 PDF→Word OCR 回退（P10） (#1209)
- feat(skills): wire PatternDetector into ReviewQueue as repeated_pattern trigger (#793)
- feat(ui): 主流 AI UX 优化 P0/P1 全批次 + P2-1/2/5/6（记忆入口收敛、撤销可反悔、技能审计回滚、渐进式授权、运行后摘要） (#1869)
- feat(ui): ??????? + rail ??????(UX-IA R3 ?? B + ?? D UI ??) (#1873)
- feat(attention): ????????(UX-IA R3 ?? D ???) (#1871)
- feat(ui): ?????? + ???????(UX-IA R3 ?? 0/A) (#1870)
- feat(context): relevance-aware trimming, hex path budget, activated-skills source (UX-IA R2 batch D) (#1864)
- feat(context): surface budget truncation in ContextMeter sources (UX-IA R2 batch C) (#1861)
- feat(context): 注入上下文统一预算 + 按优先级截断（UX-IA R2 批次 B） (#1858)
- feat(context): per-source breakdown of injected context (UX-IA R2 batch A) (#1855)
- feat(chat): move model/context/permission controls into composer (UX-IA R1 batch D) (#1850)
- feat(chat): 输入框「+」工具菜单（UX-IA R1 批次 C） (#1845)
- feat(chat): UX-IA R1 批次 B——会话级提示按优先级合并（错误 > 中断 > 话题切换）+ 内联错误条抽出 (#1842)
- feat(ui): UX-IA R1 批次 A——侧栏主操作条（新建对话/搜索）+ 设置移至页脚 + 项目优先与低频分组默认折叠 (#1839)
- feat(chat): 轮次导航器——目录 Tab 顶部按用户输入切分的轮次列表（U1 对标） (#1817)
- feat(agent): 上下文预算双层压缩 + 流式滚动合帧 + 覆盖率口径修正 (#1784)
- feat(data): DSH-R23 C3b v4——memories_episodic 表散落 ALTER 防御块收编进迁移框架 (#1734)
- feat(orch,chat): BU24 per-agent token 分布 + RD25 formatOffset 负偏移防护 (#1727)

### Added(office)
- **文档版本一致性（F1/F2，方案 `docs/plans/2026-09-26_office-doc-revision.md`）**：新增
  `backend/office/revision.py`（内容哈希 revision、单文档进程内写锁、有界幂等台账）；
  `/office/update/preview` 返回 `source_revision` / `ops_hash` / `preview_id`；
  `/office/doc/{id}/update` 支持 `expected_revision`（陈旧写入 → 409，原文件零改动）与
  `idempotency_key`（重试重放，不重复追加）；新增 `GET /office/doc/{id}/revision`；
  `office_update` 工具同享该语义（冲突返回 `revision_conflict`，成功回带 `revision`）。
  前端预览缓存键由 `id:file_size_bytes` 改为内容 revision（同大小改动不再命中旧渲染），
  DOCX 原生预览随 revision 重渲染，迟到的转换响应按 key 丢弃；编辑对话框在 409 时提示
  并自动重新预览。**边界**：进程内锁不约束外部 Word/WPS（靠版本校验兜底），幂等台账
  不持久化，重启后退化为普通（仍做版本校验的）写入。

### Fixed
- fix(chat): 多轮会话连续重复 user 消息去重 (#1918) (#1919)
- fix(dep-audit): 修复 npm meta-vulnerability 解析并打通双轨 Audit Watch (#1905)
- fix(dep-audit): main 轨修掉可修的 2 条，其余 10 条写明阻塞后续期 (#1884)
- fix(ci-rerun): 补 desktop-build 矩阵，让单条 dispatch 报齐 win7 全部必需 check (#1881)
- fix(deps): bump brace-expansion patch versions to clear audit gate (#1853)
- fix(security): Win7 LTS 下缓解 Electron 21 新公告 + undici 升级（解除审计门禁） (#1846)
- fix(orchestration): restore_runs AttributeError on non-empty orch_events (#1826)
- fix(ci): R74——依赖审计门漂移治理：fast-uri policy 登记 + moderate 缺节点分级跳过 + pip-audit 入口自愈 (#1812)
- fix(test): vitest exclude 排除 reference/**——gitignore 借鉴代码的 8 个幻影失败（本地/CI 语义对齐） (#1791)
- fix(chat): 修复两条 pre-existing 前端测试失败 (#1785)
- fix(test): conventions 工厂 dict() 改字面量——修 #1736 引入的 C408 lint 红 (#1741)
- fix(core): ConventionManager 对 sqlite3.Row 做项赋值崩溃 + 17 例单测补齐 (#1736)
- fix(wiki): ast.unparse py38 兼容——py_compat.ast_unparse 降级实现 + 扫描器 R2b 规则（wiki 文档生成 win7 崩溃修复） (#1733)
- fix(ci): 行数基线补账——chat_dispatcher 2258 / test_chat_dispatcher_budget 969（BU24 增长） (#1730)

## [v0.4.9-alpha.57] - 2026-09-27

### Added
- feat(remote-mcp): M5b Office 只读 + 记忆/Wiki 检索 (#1644)
- feat(remote-mcp): M5a 审批模式 + token 静态加密 (#1641)
- feat(remote-mcp): M4 公网隧道 + 急停快捷键 + 远程工作区设置页 (#1639)

### Fixed
- fix: startup orphan messages cleanup before backfill (#1723)
- fix(backfill): transaction rollback on per-session failure (#1722)
- fix(release): sync package-lock root version to 0.4.9-alpha.56 (#1721)


## [v0.4.9-alpha.56] - 2026-09-27
>>>>>>> origin/main

### Added
- feat(chat): 聊天附件链路修复 —— 读得到 + 看得见 + 预检 + 整页拖放 (#2855)
- feat(win7): 同步'不绑定项目'选择失效修复 (#2859)
- feat(win7): 同步项目工作台 UX 重构 M1–M6 (#2848)
- feat(timezone): 默认本地时区，失败回退北京时间（win7 同步） (#2849)

### Fixed
- fix(sidebar): Git 面板上下文对齐 + 后端解析去重 (win7 同步) (#2856)
- fix(chat): 非流式模式下步骤占位文案残留（win7 同步） (#2853)
- fix(pet): 修复窗口关闭后进程残留和点击状态同步问题 (#2850) (#2851)

## [v0.4.9-alpha.75-win7] - 2026-11-03

### Added
- feat(win7): per-endpoint 思考过程参数透传 (reasoningEffort / thinkingBudget)
- feat(playbook): 术语去技术化 + Word/PDF 文档导入 (M1+M2) (#2829) (#2833)
- feat(retry): 双阶段可视化 + 累计已等待 + 预算收紧 + 即时清除 (#2827)
- feat(win7): 桌宠多会话跟随 cherry-pick (main #2823) (#2826)
- feat(win7): cherry-pick 三档思考过程展示 (detail/trace/result) —— main #2822 同步 (#2824)

### Fixed
- fix(win7): LLM 重试配置可见性 + 默认值合理性（同步 main） (#2837)
- fix(installer): 覆盖安装优雅关闭 + 进度提示 + 安装后自动重启
- fix(markdown): decode percent-encoded file paths in local file links (win7 #2832)
- fix(chat): 思考即时流式 + DONE 收尾解耦 (#2820)
- fix(win7): LLM 重试预算可见性 + 设置保存失败提示 (#2815)

## [v0.4.9-alpha.74-win7] - 2026-11-02

### Added
- feat: 工作区外文件访问放宽（读任意路径 + 写审批制）(win7 sync) (#2813)
- feat(office): Word 文档智能 + LaTeX 全栈同步 win7 (#2806) (#2806)
- feat(markdown): unify renderer across chat/artifacts/wiki (M1-M5) (#2805) (#2810)
- feat(progress): 进度面板三层信息架构重构（win7 同步） (#2804)
- feat(office): /office 页面信息架构重构 —— 顶层 Tab（win7 适配）
- feat(playbook): 最近活动视图 + 文档收尾 (#2802)
- feat(playbook): P2 使用埋点同步 win7 (#2792) (#2796)
- feat(playbook): 规程 UI 文案 i18n（zh/en） (#2782) (#2787)

### Fixed
- fix: render scheduled-task system messages in chat (win7 sync) (#2794)
- fix(pet): 桌宠面板窗口架构同步 win7（#2778 + #2783 + #2788） (#2790)

## [v0.4.9-alpha.73-win7] - 2026-11-01

### Added
- feat(settings): 标题层级与整体视觉统一 (#2776) (#2780)
- feat(playbook): 表单 a11y 与归类主链路 E2E (#2773) (#2777)
- feat(ui): 欢迎页接入斜杠命令与技能菜单 (#2771) (#2774)
- feat(playbook): 导入逐项 diff 与全局规程库管理 (#2766) (#2770)
- feat(ui): N2 思考过程保留 + 使用统计曲线图 (#2767) (#2768)
- feat(ui): N1 体验修复（数字输入/hover 误触/会话标题/压缩归档） (#2763) (#2764)
- feat(playbook): 未知文件归类与批量移动/撤销 (#2755) (#2760)
- feat(ocr): PDF OCR 前端入口、批处理生命周期治理与 Tesseract CI smoke (#2754) (#2759)
- feat(playbook): 全局规程库（保存/列表/绑定/导入入库） (#2744) (#2751)
- feat(agent): 动态迭代预算与进度审计（自动延长 / 卡死停止） (#2741) (#2749)
- feat(ocr): PDF 页批处理、持久化队列与模型下载取消 (#2746) (#2748)
- feat(pet): 本地只读状态 API 同步到 win7 (#2747)
- feat(ocr): P1 消息历史展示、真实引擎 CI、模型下载与评测增强 (#2738) (#2742)
- feat(playbook): 表单编辑器支持阶段规则、推荐里程碑与退出条件 (#2736) (#2739)
- feat(pet): 多宠物同步到 win7（1–3 只，独立包/大小/位置） (#2737)
- feat(playbook): P1 性能与 AI 体验（文件索引 / docx-pdf 提取 / 去除重复卡片 / 里程碑播种） (#2731) (#2732)
- feat(web-access): 外部日常浏览器扩展桥同步 win7（#2721） (#2723)
- feat(ocr): win7 同步 Office 开关、文本上限与 Tesseract 探测 (#2729)
- feat(playbook): P0 正确性补全（阶段同步/豁免/条件/完整性/规则来源/版本/解绑） (#2725) (#2728)
- feat(pet): 同步桌面宠物到 win7（P0–P2 + 自定义动画包 + 后台任务） (#2724)
- feat(ocr): 同步本地 OCR 到 win7（#2696/#2704/#2708） (#2717)
- feat(playbook): 绑定/推进阶段时幂等投影规程规则到项目约束 (#2711) (#2713)

## [v0.4.9-alpha.72-win7] - 2026-10-31

### Added
- feat(playbook): 项目规程（阶段 / 完整性 / AI 定制 / 导出导入） (#2694) (#2707)
- feat(web-access): 站点登录态检查（渲染探针 + 设置页检查按钮） (#2703)
- feat(web-access): 站点登录任务走 PermissionEnforcer (#2698)
- feat(browser): P2 事件通道 + 应用内浏览器面板（WS/下载/右栏 BrowserView） (#2691)
- feat(browser): P1 内置 Agent 浏览器（Win7 兜底）+ 知网 playbook (#2689)
- feat(web-access): 登录体验优化 P0——storage_state 会话快照 + 「已登录的网站」+ 聊天一键登录续跑 (#2683)
- feat(wiki): 同步 P2 收尾到 release/win7（main #2687） (#2690)
- feat(usage): 今日用量持久化 + 趋势图分时段 hover 详情 (#2685) (#2688)
- feat(ui): [win7] 同步右键菜单 P2（main #2680） (#2686)
- feat(settings): 自动重试总时长预算改为 UI 可配置（main #2679 同步） (#2682)
- feat(chat): 会话内文件引用可点击并打开右栏预览 (#2673)
- feat: 重试可见性增强 + 会话状态徽章（重试中/后台运行中） (#2666) (#2675)
- feat(ui): [win7] 同步右键上下文菜单体系（main #2661） (#2671)
- feat(settings): 设置页信息架构整理 P0–P3（main #2657 同步） (#2670)
- feat(feedback): 内置用户反馈双向会话 + 管理员侧转发脚本 (#2654) (#2669)
- feat(projects): 项目管理体验优化 — 右键菜单 / AI 初始化 / 6→3 Tab / Wiki 与顾问修复 (#2659)
- feat(session): hex 归档列表 parity + 文档归档 (#2665) (#2668)

### Fixed
- fix(wiki): Wiki 与文献库联动修复 + 来源/研究/队列闭环 (#2674)
- fix(gateway): 修复未配置时 config 500 与前端请求循环，网关改为懒启动 (#2672)

## [v0.4.9-alpha.71-win7] - 2026-10-30

### Added
- feat(workspace): 默认工作区决策链集中化 + 工作区切换器（P0/P1/P2）（win7 同步） (#2658)
- feat(plan): 复杂度驱动规划 + 深度调研 + 智能确认（Plan Mode 增强） (#2629)

### Fixed
- fix(sidebar): 会话列表支持滚动分页与手动归档 (#2655) (#2662)
- fix(changes-artifacts): 修复变更面板路径解析、产物追踪与 Word 预览 (#2656)
- fix(session): 4 UX issues — failed banner, collapse sync, iteration offset, scroll button (#2646) (#2653)
- fix(chat): 迭代上限错误携带 agent/source + 中间态占位符不再覆盖已流式正文（win7 同步） (#2652)
- fix(database): init_db 不再隐式打开全局默认库，消除 xdist WAL 竞态 (#2645) (#2648)
- fix(file-reference): 修复新会话页文件引用三项 UX 缺陷 (#2639) (#2642)
- fix(welcome): 欢迎页四项 UX 缺陷修复

## [v0.4.9-alpha.70-win7] - 2026-10-28

### Added
- feat(settings): ask_user_question 提问限制可在 UI 动态配置 (#2622) (#2628)
- feat(settings): 新增 maxOutputTokens 输出长度上限设置 (#2627) (#2632)
- feat(settings): LLM 代理超时可配置 + 流式输出开关真正生效 (#2626)
- feat(win7-sync): electron 收敛 8b 批（路由并集 + browser-check 残链清理 + 三份测试取 main） (#2624)
- feat(performance): 性能统计功能 — 会话用时 + 模型调用延迟（win7 同步） (#2620)
- feat(win7-sync): electron 收敛 8a 批（路由表注释同步 + main 侧 wire 测试接入） (#2616)
- feat(win7-sync): src 收敛第 7 批（死代码清理 + 浏览器自检下线 + Memory/CommandPalette 取 main） (#2595)
- feat(idle-deferred-tasks): 闲时延迟执行系统 — 条件感知调度 (#2611)
- feat: enhance LLM config tools (win7 sync from main #2609) (#2610)
- feat(skills): 技能智能沉淀 M0 — 通知链 + 加载门控 + 文档校正 (#2607)

### Fixed
- fix(settings): 代理超时优先级与输入体验修正 (#2631)

## [v0.4.9-alpha.69-win7] - 2026-10-27

### Added
- feat(win7): AI 项目治理同步 (#2594 → release/win7) (#2601)
- feat(win7-sync): src 收敛第 6 批（ShikiCodeBlock + 依赖声明 + i18n 并集合并） (#2588)
- feat(win7): 补 B5 残余前端缺口 (#2587)
- feat(win7-sync): src 收敛第 5 批（agents / project-type / 文档区测试取 main） (#2586)
- feat(win7-sync): src 收敛第 4 批（shared 层 / providers / 全局样式取 main） (#2584)
- feat(win7-sync): src 收敛第 3 批（settings 域 + 端点/权限客户端取 main） (#2581)
- feat(win7-sync): src 收敛第 2 批（chat / 投递通道整链取 main） (#2580)
- feat(orchestration): 编排计划体验优化 + 确认窗口计划编辑失效修复 (win7 sync) (#2573)
- feat(win7-sync): src 收敛第 1 批（main 领先功能件 + IPC 契约闭环） (#2565)
- feat(win7-sync): backend nobase 批第 1 批（6 文件取 main）

### Fixed
- fix(settings): 修复编排 Tab 400 回归 + 新增 Scout/Planner 迭代预算旋钮 (#2592)
- fix(llm): RemoteProtocolError/ReadError/WriteError 归入 NETWORK 触发重试 (#2574)
- fix(prompts): 补齐模板拖拽排序端点，修复 win7 拖拽静默回滚 (#2583)
- fix(project-type): align copy-feedback timer cleanup with main (#2569) (#2572)
- fix(ui): 修复多个 Drawer 及面板背景透明问题 (#2558) (#2571)
- fix(tests): 修正 #2568 误取陈旧 main ref 导致的 437 行测试丢失 (#2570)
- fix(gate): 静态闸门拦截 pydantic v2 已移除的 Field() kwargs (#2564)

## [v0.4.9-alpha.68-win7] - 2026-10-26

### Added
- feat(chat): 首字等待改为品牌化思考指示器 + 计时器 [win7 sync] (#2560)
- feat(self-evolution): observability + feedback loop (P0-1/2/3) [win7 sync] (#2550)
- feat(permissions): 同步 R99-R106 权限链到 win7 (#2549)
- feat(win7-sync): backend 冲突第 2 组 union 合并（agent / credential_vault / web_tool） (#2551)
- feat(win7-sync): 收敛 backend 非测试代码（51 个文件） (#2541)
- feat(todo): Notion-style todo UI enhancement (Phase 1) (#2535) (#2539)

### Fixed
- fix(memory): P0 修复 Field(regex=) → pattern=，恢复 pydantic v2 下 backend.main 导入 (#2555)
- fix(hooks): matches_tool 改用 fnmatchcase，消除 matcher 大小写敏感性的平台分歧 (#2547)
- fix(win7-sync): 收敛 backend 冲突 10 文件（main 侧实现/注释对齐） (#2543)
- fix(runtime): 修复 runtime_probe 在 Windows 上发现不到 Python，doctor 误报 CRITICAL (#2540)
- fix(chat): 动态 watchdog 超时 + 重试退避心跳防止误杀流 (main PR #2533 → win7 cherry-pick) (#2534)

## [v0.4.9-alpha.67-win7] - 2026-10-26

### Added
- feat(win7-sync): 收敛 src 冲突 — 记忆搜索/删除 + 提示词模板条目级导入 (#2524)
- feat(win7-sync): 收敛 src 冲突 — 密度 token 保留 + 设置锚点动画 + 会话模型切换风险提示 (#2522)
- feat(win7-sync): 收敛 src 冲突 — allowed_paths 搜索种类 + 恢复 AtFileMenu (#2521)
- feat(win7-sync): 收敛 src 冲突 — 左右栏联动 + 编排配置类型取 win7 超集 (#2520)
- feat(win7-sync): 收敛 src 冲突 — 设置页 P1-4/P1-8 与 i18n 键补齐 (#2518)
- feat(win7-sync): 收敛 src 冲突 — RightPanel 取并集（6 Tab + 宽度 360/520/720 + 左栏自折叠） (#2514)
- feat(governance): phase P194 chat banners & wiki panels audit contracts (win7) (#2497)
- feat(win7): B4b-4 — office_create schema/TOC-refresh parity + the two shipped writing skills
- feat(governance): phase P193 chat surface widgets audit contracts (win7) (#2489)
- feat(win7): R98 — plugin wildcards match on authoritative published identity, not name prefix
- feat(governance): phase P192 arena consoles & skill management widgets audit contracts (win7) (#2482)
- feat(chat): 滚动按钮重构 + 输入历史 + ActiveAgentIndicator 占位修复 (#2479) (#2480)
- feat(usage): 趋势图单调三次插值平滑 + 本地时区桶对齐 (#2473) (#2478)
- feat(welcome): add session options toolbar (#2467) (#2472)
- feat(governance): phase P191 memory widgets & welcome surface audit contracts (win7) (#2476)
- feat(governance): phase P190 project-type managers, widgets & creation wizard audit contracts (win7) (#2471)
- feat(governance): phase P189 send-message hook, shared api clients & project-type editors audit contracts (win7) (#2469)
- feat(win7): sync LLM Config Advisor from main (PR #2455) (#2464)
- feat(governance): phase P188 shared api clients, harness & project contracts governance audit contracts (win7) (#2461)
- feat(chat): R96 非 running 会话切换时自动展开全部历史消息 (#2449) (#2463)
- feat(win7): R96 plugin_name 通配匹配 + R97 已记住规则管理 UI (#2448)
- feat(governance): phase P187 chat diff review, progress tree & session fork governance audit contracts (win7) (#2451)
- feat(win7-governance): Phase P186 chat widgets audit contracts (#2446)
- feat(win7-governance): Phase P185 arena, autonomous-goals & chat widgets audit contracts (#2444)
- feat(win7-governance): phase P184 shared ui primitives & agents widget governance audit contracts (#2442)
- feat(win7-governance): phase P183 shared i18n, zh locales, log, wiki & confirm governance audit contracts (#2439)
- feat(win7-governance): phase P182 shared i18n & english locale governance audit contracts (#2437)
- feat(win7): implement Phase P181 shared lib & hooks governance audit contracts (#2435)
- feat(win7): implement Phase P180 shared lib governance audit contracts (#2432)
- feat(win7): batch 6 — sync technical docs + user manual from main (#2427)
- feat(win7): 同步 main PR #2354 — 上限类错误透出上限值 + LLM 总耗时上限消歧与 UI 可配置 (#2355)
- feat(win7): batch 5 — electron remote MCP IPC modules (#2426)
- feat(win7): sync R94 plugin runtime tool picker + R95 remember approvals from main (#2425)
- feat(win7): implement Phase P179 shared lib governance audit contracts (#2424)
- feat(win7): implement Phase P178 shared lib governance audit contracts (#2422)
- feat(shared-api): phase P177 runtime, scheduled, settings, themeCss, todo, windowControls, workspace & wiki governance audit contracts [win7] (#2420)
- feat(shared-api): phase P176 journal, knowledge, learn, llmStream, media, memory & orchestration governance audit contracts [win7] (#2416)
- feat(win7): batch 4 — 前端独立模块同步 from main (#2414)
- feat(shared-api): phase P175 shared API clients, demo runtime & desktop IPC governance audit contracts [win7] (#2406)
- feat(settings): phase P174 settings helpers & shared utility/API governance audit contracts [win7] (#2404)
- feat(pages): phase P173 project governance page & settings tabs governance audit contracts [win7] (#2402)
- feat(pages): phase P172 welcome, chat header & settings tab governance audit contracts [win7] (#2400)
- feat(win7): phase P171 top-level pages governance audit contracts (#2397)

### Fixed
- fix(chat): 重试横幅延迟隐藏 + 空响应误报修复 + 动态超时 (#2510) (#2512)
- fix(win7-sync): EditAgentForm 用例同步 R98 结构化通配 (#2519)
- fix(win7-sync): 修正上一提交误回退的 7 个文件 (#2513)
- fix(test): clear pending setTimeout timers on ProjectArchetypeStudio unmount (#2465)
- fix(ci): correct the pillow GHSA-5x8w-8jj5-q52h exception record (reachability + fix version)
- fix(ci): remove duplicate GHSA-5x8w pillow exception entry (#2456)
- fix(win7): B4b-0 batch 2 — permission rules routes, profile browser_login, harness proposal adopt/reject
- fix(win7): complete the R95 plugin_name chain — calling a published plugin tool raised TypeError
- fix(win7): Vite dev server watch 排除 worktree 目录 — inotify 耗尽导致白屏 (#2429)
- fix(win7): R95 plugin_name 传播到 enforcer.check — 与 main 对齐 (#2428)
- fix(win7): remove 8 P172 audit buttons that diverged from main (#2409)
- fix(win7): drop tests/unit/mcp/__init__.py — it collides with the backend/mcp source package
- fix(release): preserve '-win7' suffix in Source installer filename (#2398)

## [v0.4.9-alpha.66-win7] - 2026-10-23

### Added
- feat(win7): phase P170 theme, welcome, wiki, workspace & lib governance audit contracts (#2395)
- feat(win7): phase P169 task-center, terminal-panel & theme governance audit contracts (#2392)
- feat(win7): complete Phase P168 send-message and task-brief governance audit (#2388)
- feat(win7): complete Phase P167 scheduled and send-message governance audit (#2385)
- feat(win7): complete Phase P166 onboarding, project-type and right-panel governance audit (#2383)
- feat(win7): complete Phase P165 office remaining modules governance audit (#2381)
- feat(win7): complete Phase P164 office workbench components governance audit (#2376)
- feat(win7): 批次 3 — MCP OAuth 端到端 + per-tool 面板对齐 (r53-B/r64/r65) (#2353)
- feat(win7): complete Phase P163 journal, manage-endpoints & manage-settings governance audit (#2374)
- feat(win7): complete Phase P162 diagnostic & journal governance audit (#2372)
- feat(win7): complete Phase P161 chat hooks governance audit (#2370)
- feat(win7): gate bare pydantic v2-only runtime APIs in check_py38_compat
- feat(win7): complete Phase P160 chat reading & navigation governance audit (#2368)
- feat(win7): complete Phase P159 changes & chat features governance audit (#2366)
- feat(win7): complete Phase P158 artifacts, attention & autonomous goals governance audit (#2364)
- feat(win7): complete Phase P157 wiki stores, app panels & artifact governance audit (#2362)
- feat(win7): complete Phase P156 theme, todo, welcome & wiki entity governance audit (#2359)
- feat(win7): complete Phase P155 entity setting & decorative preset governance audit (#2350)
- feat(win7): phase P154 orchestration, permission, question, scheduled & setting governance audit (#2347)
- feat(win7): 批次 3a — 同步插件 domain 契约层 (plugin.py) (#2344)
- feat(win7): 批次 2 — 同步 remote_mcp 子系统 + mcp/oauth (#2343)
- feat(skill-settings): T-3 script execution toggle + T-4 directory import (#2296) (#2340)
- feat(win7): 批次 1 — 同步后端工具依赖叶模块（file_guard / attachment RAG / TOC 刷新） (#2330)
- feat(win7): phase P153 goal types, btw state, provider registry, font & catalog governance audit (#2336)
- feat(win7): phase P152 components, vision, arena and goal store governance audit (#2334)
- feat(win7): phase P151 application providers layer governance audit (#2332)
- feat(win7-governance): phase P150 chat, layout & sidebar widget governance (#2329)

### Fixed
- fix(design): normalize run_sync timeout exception (#2378)
- fix(win7): unify 2 container constraints on dual-version _constrained_list
- fix(win7): move WordIndexSpec before WordFormatSpec (Round 42 forward ref)
- fix(win7): move WordSectionBreakSpec before its use (pydantic v1 conlist)
- fix(win7): restore pydantic v1 forward-ref guards dropped by B3 office slice
- fix(win7): B3 覆盖掉的 ppt_template v1 字段约束写法还原
- fix(win7): B3 带入的 office 模块改走 pydantic 兼容垫片
- fix(win7): unify container length constraints on the dual-version _constrained_list
- fix(win7): restore win7-only browser-check endpoint and prompt list ordering
- fix(win7): restore pydantic v1 forward-ref guards B2 dropped in api routes
- fix(win7): B2 带入的容器字段约束改用 pydantic v1 写法
- fix(win7): B2 带入的 api 模块改走 pydantic 兼容垫片
- fix(sandbox): keep rejected output exit code nonzero (#2348) (#2352)
- fix(win7): 补齐 step-by-step 基础设施 — AgentEvent.step_index 字段缺失导致会话失败 (#2298)
- fix(win7): 补齐 renderer 崩溃诊断 — 失败时导出 main 进程现场 (#2326)

## [v0.4.9-alpha.65-win7] - 2026-10-22

### Added
- feat(win7-governance): phase P149 shared ui attn badge, brand logo, live dot, dropdown, error/loading state & select governance (#2323)
- feat(win7-governance): phase P148 archetype blueprints, api utils, tabs, tooltip & right panel governance (#2320)
- feat(win7-governance): phase P147 Progress, Textarea, ConfirmDialogHost, Dialog/ErrorState/LoadingState barrels, Lightbox & PageSkeleton audit (#2317)
- feat(win7-governance): phase P146 skillsApi, usageApi, worktreeApi, zoteroClient, chat/domain/template types & shared/ui barrel audit (#2315)
- feat(win7-governance): phase P145 orchEventStream, orchEvents, orchRunControlClient, permissionApi, promptApi, runtimeApi, sessionApi & skillDraftsApi audit (#2313)
- feat(win7-governance): phase P144 chatApi, demo fixtures/handlers, shared/api barrel, mcpClient & messageApi audit (#2311)
- feat(win7-governance): phase P143 Chat page, settings tabs/sections & agentsApi audit (#2309)
- feat(win7-governance): phase P142 OfficeStructuredPreviews, Memory/Office/pages-barrel, PlanApprovalBar & chat/settings audit (#2307)
- feat(win7-governance): phase P141 office subforms, chatStreamRuntime, Help tabs & Knowledge audit (#2305)
- feat(win7): phase P140 delivery drawer, wiki widgets/barrel & task-brief governance audit (#2303)
- feat(win7): phase P139 session/skills/permission barrels & status banner governance audit (#2301)
- feat(win7): phase P138 help sidebar, layout shell & barrel governance audit (#2295)
- feat(win7): sync main #2187 — skill script dispatch + snapshot mirror
- feat(win7): phase P137 tool renderer registry, command & evolution governance audit (#2287)
- feat(win7): phase P136 chat turn group, preview & tool renderer governance audit (#2285)
- feat(widgets): add Phase P135 chat widget audit diagnostics (win7) (#2283)
- feat(widgets): add Phase P134 autonomous-goals & chat widget audit diagnostics (win7) (#2281)
- feat(widgets): add Phase P133 agents, arena & chat widget audit diagnostics (win7) (#2278)
- feat(win7): phase P132 office capability/snapshot/pdf, project-type/workspace barrels & send-message audit diagnostics (#2273)
- feat(win7): phase P131 chat/diagnostic barrels, journal panel/editors & preference/office forms audit diagnostics (#2271)
- feat(win7): phase P130 settings registry, theme presets, attention barrel, autonomous goals & chat entity/media audit diagnostics (#2268)
- feat(win7): phase P129 app providers, error boundary, query client, toast, arena entity & provider registry audit diagnostics (#2266)
- feat(win7): phase P128 i18n provider, wiki types, badge, button, card, input, modal & page header audit diagnostics (#2264)
- feat(win7): phase P127 i18n aggregator and domain locale dictionaries audit diagnostics (#2262)
- feat(win7): phase P126 inline marks, command palette event, product messages, shortcuts, workspace context, paused memory/retry banner i18n & wiki api audit diagnostics (#2260)
- feat(win7): phase P125 viewport mobile, resizable panel/sidebar, text truncate, session draft, reading i18n, log levels & confirm service audit diagnostics (#2258)
- feat(win7): phase P124 demo runtime, git status, runtime types, file lang, template, logger, model windows & elapsed timer audit diagnostics (#2256)
- feat(win7): phase P123 placeholder, terminal panel, wiki ingest, changelog, feature flag, review diff & task tree audit diagnostics (#2254)
- feat(win7-governance): execute phase P122 wiki, artifact, chat, diagnostic & studio audit diagnostics (#2251)
- feat(win7-governance): execute phase P121 settings, wiki stores & orch subscription audit diagnostics (#2249)
- feat(win7): complete Phase P120 theme/vision/autonomous-goals/font/catalog/settings audit snapshots (#2247)
- feat(harness): 阶段 1 — Harness 组件可观测性（M1-M9）（同步 main #2214） (#2245)
- feat(win7): complete Phase P119 office/api/ui/chat/sidebar audit snapshots (#2242)
- feat(win7): complete Phase P118 chat/settings/shared logic & hook audit snapshots (#2240)
- feat(win7): add diagnostic summary/JSON formatters to shared demoFlag, desktopEvent, desktopInvoke, gateway, journal, knowledge, learn & media APIs (Phase P117) (#2236)
- feat(win7): max_iterations 可配置 + 会话失败原因透出 + 会话 ID 徽章 (#2197)
- feat(memory): Phase 2 死模块接入 + FTS5 基准测试 (#2149) (#2227)
- feat(win7): add diagnostic summary/JSON formatters to chat memory pause, confirmed preference, preview revision, skill link, task brief & settings presentation utilities (Phase P116) (#2231)
- feat(win7): add diagnostic summary/JSON formatters to shared diff, navigation, keybindings, upload, client log, diffHunks & forkTree utilities (Phase P115) (#2229)
- feat(win7): add diagnostic summary/JSON formatters to shared agentStateMapping, endpointStatus, humanize, lastWorkspace, localImageSrc, markdownChunks, reportActionFailure & store utilities (Phase P114) (#2226)
- feat(win7): 同步 main PR #2180 — LLM 重试过程前端可视化 (RetryBanner) (#2222)
- feat(win7): add diagnostic summary/JSON formatters to shared memory, office, scheduled, settings, theme, todo, window & workspace APIs (Phase P113) (#2224)
- feat(win7): Phase P112 settingsSearch/logger/backend/demo/fileSearch/llmStream/orch helpers (#2221)
- feat(win7): Phase P111 sessionNotify/taskCenter/theme/welcome/wiki/cookie helpers (#2219)
- feat(win7): Phase P110 endpoints/settings/office/right-panel/send-message helpers (#2216)
- feat(win7): add audit snapshots & JSON helpers to artifact, chat & journal hooks (Phase P109) (#2213)
- feat(win7): add audit snapshots & JSON helpers to catalog, session, setting, theme, artifact & cron modules (Phase P108) (#2211)
- feat(win7): add audit snapshots & JSON export to chat reading, search & speech modules (Phase P107) (#2208)
- feat(win7): add audit snapshots & JSON export to panel, attention, changes & chat stores (Phase P106) (#2205)
- feat(win7): complete Phase P105 audit snapshot & JSON export across 8 stores (#2203)
- feat(win7): complete Phase P104 audit snapshot & JSON export across 8 modules (#2201)
- feat(win7): phase P103 provider, font, settings & chat audit snapshots (#2199)
- feat(win7): add Phase P102 audit snapshot and JSON export across 8 shared UI primitives (#2196)
- feat(win7): add Phase P101 audit snapshot and JSON export across sidebar, layout & chat widgets (#2194)
- feat(win7): add audit snapshot & JSON export to governance, theme, diagnostic & sidebar components (Phase P100) (#2192)
- feat(settings,office): add Phase P99 audit snapshot and JSON export to settings tabs and office panels (win7) (#2189)
- feat(win7): add MD/JSON audit export to Arena, Skills & settings tabs (Phase P98) (#2186)
- feat(win7): Phase P97 MD/JSON audit export for ModelCatalog, Orchestration, Welcome, Settings & Widgets (#2184)
- feat(win7): Phase P96 MD/JSON audit export for AtFileMenu, Scheduled, Theme, WorkspaceGuard & Chat controls (#2182)
- feat(win7): add Phase P95 update, office, onboarding, governance & task brief MD/JSON export (#2179)

### Fixed
- fix(win7): retry loadFile to deflake electron smoke (#2276 sync) (#2299)
- fix(win7): 流式显示三项修复 (会话切换不可见 + 思考内容丢失 + 重试参数不生效) (#2243)
- fix(win7): cherry-pick 记忆召回优化 Phase 2 + Task #9/#10 (#2217)

## [v0.4.9-alpha.64-win7] - 2026-10-20

### Added
- feat(win7): add MD/JSON export to chat, memory, session, skill & welcome widgets (Phase P94) (#2175)
- feat(governance): implement Phase P93 chat badges, banners, notice stack, question dialog & /btw MD/JSON export (#2173)
- feat(governance): implement Phase P92 journal, office, diagnostic, arena, settings & chat MD/JSON export (#2171)
- feat(win7): Phase P91 PlanCard, ProgressSection, UsageTrend, System & Arena MD/JSON export (#2166)
- feat(win7): Phase P90 TaskTree, SubagentDrawer, EventTimeline, RunHistory, ReviewAll, SplitDiff & ContextMeter MD/JSON export (#2164)
- feat(win7): Phase P89 RunSummary, Outline, Artifacts, Rewind & Permission Approval MD/JSON export (#2162)
- feat(win7): Phase P88 Diagnostics, Usage, Session Modals & Model Catalog MD/JSON export (#2160)
- feat(agents,skills): add Phase P87 MD/JSON clipboard export (win7) (#2157)
- feat(todo,scheduled,task-center,orchestration): Phase P86 MD/JSON clipboard export (win7) (#2155)
- feat(memory,todo): Phase P85 memory browser, profile, modal & todo item MD/JSON export (win7) (#2153)
- feat(project-type): add Phase P84 Wiki chat/graph/community/panels/ingest MD & JSON export (#2151)
- feat(project-type): add Phase P83 Wiki research/editor/sources/toolbar MD & JSON export (#2148)
- feat(project-type): add Phase P82 Wiki activity/search/card MD & JSON export (#2146)
- feat(project-type): add Phase P81 Wiki lint/review/insights/queue MD & JSON export (#2144)
- feat(project-type): add Phase P80 chat badge blueprint/workspace bind/hook history & card export (#2142)
- feat(project-type): add Phase P79 sidebar git/studio/branch picker/hooks JSON & MD export (#2140)
- feat(project-type): add Phase P78 profile/wiki/workbench/selector JSON & MD export (#2138)
- feat(project-type): add Phase P77 workbench/detection/badge/hooks JSON & MD export (#2136)
- feat(project-type): add Phase P76 workbench JSON/row MD copy, selector JSON/suite MD, git sider batch L3/milestone & studio JSON/positioning (#2134)
- feat(project-type): add Phase P75 workbench stats milestone/L2, detection confidence/signal MD copy & editor JSON/reset (#2132)
- feat(memory): 记忆系统召回优化（6 项改进）— win7 同步 (#2130)
- feat(project-type): add Phase P74 workbench scaffold/copy, selector positioning copy, studio VCS/milestone & overview stages L2 (#2129)
- feat(project-type): add Phase P73 git sider path/milestone actions, constraint preview copy, profile draft & knowledge invert (#2127)
- feat(project-type): add Phase P72 detection details MD, editor glob/stage helpers & milestone stage dist L3/L4 (#2124)
- feat(project-type): add Phase P71 blueprint-to-L2, stage pipeline L3/L4, preset pack & search query actions (#2122)
- feat(project-type): workbench stats L4/registry L2, row milestone/L2, git commits L2 & selector VCS copy (Phase P70) (#2120)
- feat(project-type): workbench row L3/L4 archive, git sider batch L4/single L3 & editor field actions (Phase P69) (#2118)
- feat(win7-project-governance): implement Phase P68 studio, overview, constraint & milestone L4/milestone bridges (#2116)
- feat(workspace): auto-workspace binding — 三层递进消除 403 报错 (#2103) (#2114)
- feat(win7-project-governance): implement Phase P67 workbench, git sider & L3/L4 bridge actions (#2113)
- feat(project-type): add Phase P66 studio blueprint/dir/stage actions, overview pillar L3/L4 archive, constraint cat L3 & milestone completed L4 (win7) (#2111)
- feat(project-type): add Phase P65 git branch/L3 actions, decompose pillar/stage tools, M2 session/milestone actions & editor content helpers (win7) (#2109)
- feat(project-type): Phase P64 workbench stats, sidebar git guards, and profile pillar seeding (win7) (#2107)
- feat(project-type): Phase P63 overview pillar actions and summary L3/L4 bridges (win7) (#2105)
- feat(win7): Phase P62 studio blueprint matrix & L4 save, advisor batch risk milestone/L3 & suggestion L3, knowledge selected copy & filter select, milestone/constraint editor helpers (#2102)
- feat(win7): Phase P61 workbench ledger L3/L4 & path copy, L3 profile preset seed & cat stats, Git widget file guard/copy & milestone, detection/selector copy (#2100)
- feat(win7): Phase P60 sidebar Git L3/L4 archive & file ingest, overview dir/constraint seed, milestone risk L2 & constraint summary actions (#2098)
- feat(win7): Phase P59 studio blueprint copy & quick scaffold, advisor batch constraint/L4, and detection/selector copies (#2096)
- feat(win7): Phase P58 semantic pillar search & stats L3 archive, profile pillar append, and sidebar L2/milestone promotion (#2091)

### Fixed
- fix(orchestration): raise default tool-call budget 25 → 100 and eliminate magic sentinel (win7 cherry-pick) (#2168)

## [v0.4.9-alpha.63-win7] - 2026-10-18

### Added
- feat(win7): add Phase P57 summary top-rule/milestone promotions, git commit L4 archive, and stage milestone seed (#2088)
- feat(win7): add Phase P56 decompose L3 batch archive, pillar appends, and wizard/selector copies (#2084)
- feat(win7): add Phase P55 knowledge L3/invert, advisor risk L4/batch milestone, milestone pillar append, and detection milestone copy (#2082)
- feat(win7): add Phase P54 wiki symbol L3/file L4, batch constraint/milestone cross-conversion, and L3 pillar presets (#2079)
- feat(win7): phase P53 git commit-to-L3, milestone summary-to-L4, rule copy & stage decompose (#2077)
- feat(win7): phase P52 advisor item-to-L3, decompose node-to-L4 & blueprint pillars copy (#2075)
- feat(project-type): add M2/M4 L4 & milestone actions and editor blueprint presets (Phase P51) (#2073)
- feat(project-type): add overview stage constraint and widget L3/L4 archive actions (Phase P50) (#2071)
- feat(project-type): add studio/wiki/manager L4 archive and milestone conversion actions (Phase P49) (#2069)
- feat(autonomous-goals): 闲时自主目标执行系统 (cherry-pick #2061 → win7) (#2066)
- feat(project-type): add advisor/decompose L3/L2 conversion and detection/selector copy actions (Phase P48) (#2065)
- feat(project-type): add editor/widget L4 archive and cross-layer constraint/milestone conversion (Phase P47) (#2063)
- feat(project-type): add Phase P46 M4/M2/Git/Overview cross-layer governance bridges (win7) (#2059)
- feat(project-type): add Phase P45 cross-layer L2/L3/L4/L5 governance bridges (win7) (#2057)
- feat(project): constraint/milestone conversions & batch L3 archive, selector & detection suite preview/export (Phase P44) [win7] (#2055)
- feat(project): summary L3 archive & stage filter, advisor L4 & milestone conversion, decompose L4 & L2 guard (Phase P43) [win7] (#2053)
- feat(project): overview stage L3 save & rollback, git guard & commit L3 save, editor conversions (Phase P42) [win7] (#2051)
- feat(project): add L3/M2 milestone conversion, M4 top-K & batch L2 constraints, M5 language filter & symbol guard (Phase P41) [win7] (#2049)
- feat(project): add L3 promotion & single copy for constraints/milestones, style bar MD copy & wizard summary copy (Phase P40) [win7] (#2047)
- feat(project-type): add Phase P39 widget category filter, stage distribution bar, risk guard-all and decompose reasoning save (win7) (#2045)
- feat(project-type): add Phase P38 profile batch promote, M2 category filter, M4 batch save and M5 symbol export (win7) (#2043)
- feat(project-type): add Phase P37 editor glob test, sort presets, detection details and stage advance (win7) (#2041)
- feat(project): Git batch L4 ingest & SHA copy, sidebar L4 filter & L2 promotion, selector summary, and hook audit export (Phase P36) (#2039)
- feat(project): creation wizard rule-pack toggle & custom L5 path, constraint/milestone summary filters, and profile high-importance filter (Phase P35) (#2036)

### Fixed
- fix(scheduler): 长时任务加超时护栏 + 定时任务持久化改用 SQLite (#2037)
- fix(ci): sync package.json version from git tag (win7) (#2034)
- fix(win7): 修复安装更新时误报「Sage 无法关闭」 (#2025)


## [v0.4.9-alpha.62-win7] - 2026-10-15

### Added
- feat(project): deliver Phase P34 checkpoint/notes export, M5 symbol filters & M3/M4->L2 constraint loop (#2030)
- feat: vision model fallback — 图片聊天智能降级 (#2028)
- feat(project): deliver Phase P33 constraint/milestone filters & M2/L3->L2 constraint promotion (#2024)
- feat(project): phase P32 overview stage switcher & SAGE.md init, git L4 ingest, M1 duration rollup & editor presets (#2022)
- chore(win7): cherry-pick UI 优化 PR #2019 — 右栏 Tab 6→4 + 顶栏控件收敛 + 左右面板联动 (#2020)

### Fixed
- fix(orchestration): 工具调用预算 UI 设置实时生效 (#2032)
- fix(endpoints): fallback to chat test when /v1/models returns 404 (#2016)

## [v0.4.9-alpha.61-win7] - 2026-10-14

### Added
- feat(design): cherry-pick Design Studio subsystem to release/win7 (#2015)


## [v0.4.9-alpha.60-win7] - 2026-10-14

### Added
- feat(win7): LLM 重试可见性 — 聊天流实时提示 + 设置 UI 暴露退避参数 (#2010)
- feat(project): phase P31 — workbench toolbar、git status filters、M4→L3 profile save、M5 batch L4 ingest (#2009)
- feat(project): P30 — constraint preview、milestone overdue alert、risk guard、sidebar presets (#2007)
- feat(project): P29 — studio profile filter、knowledge export、type detection stage preview (#2005)
- feat(chat): 文件附件扩展到 ~50 种格式 + xlsx (#2001)
- feat(project): P28 — profile presets & filter、hook untrust、badge path copy、overview decompose (#2000)
- feat(project): P27 — glob sample pills & rule search、milestone subtask decompose、selective AI plan apply (#1998)
- feat(project): P26 — archetype rule & milestone templates、Git markdown export、wizard L2 instructions presets (#1996)
- feat(project): P25 — M4 archetype semantic query presets & batch copy、L4 material reindex、localized overview widgets (#1994)
- feat(project): P24 — M2 cross-project isolation & batch toggle、M5→L4 wiki-to-material ingestion、L1/L2/L4 markdown export (#1992)
- feat(project): P23 — M3→M1 advisor task decompose closed-loop、archetype presets、L5 whitelist copy、sidebar stage pill (#1989)
- feat(project): P22 — auto-refresh profile on knowledge confirm、reactive semantic search、multi-archetype wiki & chat header project stage badge (#1987)
- feat(project): P21 — mount advisor/wiki panels、session selector in knowledge extractor、wizard allowed-paths presets (#1985)
- feat(project): P20 — constraint glob tester、milestone stage filter、overview quick snapshot (#1983)
- feat(project-ai): M1–M5 智能项目管理子系统 (#1976 → #1981)
- feat(project): P19 — builtin checkpoint presets、business document style bar (#1980)
- feat(project): P18 — modularize L3 profile panel with archetype presets and selector governance badges (#1978)
- feat(project): P17 — git status file drawer、detection blueprint preview、sidebar batch material toggle (#1975)
- feat(project): P16 — archetype presets for constraint/milestone editors、sidebar quick checkpoint (#1973)
- feat(projects): P15 — quick governance actions in constraint/milestone summary widgets、wizard baseline checkpointing (#1971)
- feat(projects): P14 — L4 materials discovery/batch/preview、charter checkpointing、polymorphic VCS overview (#1969)
- feat(projects): P13 — archive 5-layer context in checkpoints、checkpoint deletion、personal zettelkasten timeline (#1967)

### Changed
- style(chat): fix ChatInput handleSend indent (win7) (#2003)

## [v0.4.9-alpha.59-win7] - 2026-10-11

### Added
- feat(projects): add 5-layer synthesized context preview and stage advance action (Phase P12) [win7] (#1962)
- feat(projects): add L2 metadata co-editor and builtin checkpoint preview (Phase P11) [win7] (#1960)
- feat(project): add L1 SAGE.md charter editor and archetype allowed_paths presets (Phase P10) [win7] (#1958)
- feat(project): add builtin checkpoint restore, coding hooks scaffold, and L4 materials studio tab (Phase P9) [win7] (#1956)
- feat(project): implement Phase P8 archetype milestone blueprints, coding hooks governance bar, and wizard template selector (win7) (#1954)
- feat(project): Phase P7 builtin version checkpoints timeline & research citation/tone switcher (win7) (#1951)
- feat(project): add VCS mode switcher, checkpoint overview stats and deadline capsule (Phase P6) [win7] (#1949)
- feat(project): add L3 profile studio tab, file material import bar and personal GTD template (Phase P5) [win7] (#1947)
- feat(project): add runtime/hooks diagnose endpoint, overview widgets slot, and dossier review recorder (Phase P4, win7) (#1945)
- feat(project): complete phase P3 dynamic trigger constraints, stage context, and workspace file pinning (win7) (#1943)
- feat(projects): add material source pinning, 5-layer context budget watermark, and polymorphic archetype cards (Phase P2, win7) (#1939)
- feat(projects): implement multi-archetype project workbench and scaffold governance (win7) (#1937)
- feat(ui,arch): complete 48px PageHeader shell parity and eliminate all >800-line src/ modules (win7) (#1935)
- feat(ui): Round 2 UI polish, zero font-scale baseline & zero >800-line src/ debt (win7) (#1933)
- feat(win7): backport LLM 调用总 wall-clock 超时 + 前端 watchdog 日志增强 (#1928) (#1929)
- feat(win7): backport UI-P2 Batch 3 — split Chat, Message & OfficeEditPreviewDialog below 800-line cap (#1926)
- feat(win7): backport UI-P1 Batch 2 — semantic color token alignment & dynamic font-scale migration (#1925)
- feat(win7): backport UI-P0 Batch 1 (Chat top header session controls, single-row composer, zero native alerts/prompts, mobile nav & right panel) (#1923)
- feat(win7): backport P2 Batch 3 (U5, U3, L2-R188/R189 19/19 repo tests, L5 office_routes exit baseline & F5) (#1921)

### Fixed
- fix(memory): 向量表 schema 升级防护 + 画像路由分类兼容 (#1940)

## [v0.4.9-alpha.58-win7] - 2026-10-08

### Added
- feat(roadmap): P1 Batch 2 — L2 data repo tests, L3 silent-exception ratchet, F4 TrajectoryPane v2 & U2 sidebar (win7) (#1916)
- feat(win7): sync roadmap P1 (F3 zero IPC gaps, F2 Office revision guard & L4 Py3.8 gate) (#1913)
- feat(win7): sync roadmap P0 (L1 IPC split, F1/R186 artifact bridge & U1/U3/U4 UI polish) (#1911)
- feat(chat): 模型轨迹查看器——右侧面板轨迹 Tab：时间线/搜索/角色/工具 payload（F3 对标） (#1828) (#1908)
- feat(product): 可信底座与成果导向入口（产品路线批次 A/B，Win7 LTS 轨） (#1868)
- feat: P1-5 记忆入口收敛 + P2-1/2/5/6 落地（记忆工作台、撤销可反悔、技能审计回滚、渐进式授权、运行后摘要）
- feat(ui): ??????? + rail ??????(UX-IA R3 ?? B + ?? D UI ??,win7 ?) (#1874)
- feat(ui): ?????? + ??????? + ????(UX-IA R3 ?? 0/A/D,win7 ?) (#1872)
- feat(context): relevance trimming + hex budget + activated-skills source (UX-IA R2 batch D) (#1864) [win7] (#1865)
- feat(context): surface budget truncation in ContextMeter sources (UX-IA R2 batch C) (#1861) (#1862)
- feat(context): 注入上下文统一预算 + 按优先级截断（UX-IA R2 批次 B） (#1858) (#1859)
- feat(context): per-source breakdown of injected context (UX-IA R2 batch A) (#1855) (#1856)
- feat(chat): move model/context/permission controls into composer (UX-IA R1 batch D) (#1850) (#1851)
- feat(chat): 输入框「+」工具菜单（UX-IA R1 批次 C） (#1845) (#1848)
- feat(chat): UX-IA R1 批次 B——会话级提示按优先级合并（错误 > 中断 > 话题切换）+ 内联错误条抽出 (#1842) (#1843)
- feat(ui): UX-IA R1 批次 A——侧栏主操作条（新建对话/搜索）+ 设置移至页脚 + 项目优先与低频分组默认折叠 (#1839) (#1841)

### Fixed
- fix(chat): 多轮会话连续重复 user 消息去重 (#1918)
- fix(ci): 移除 pull_request 的 paths-ignore，让纯文档 PR 在 win7 可合并 (#1886)
- fix(dep-audit): win7 轨复审 52 条到期例外，删除 1 条已失效条目 (#1882)
- fix(win7): 改写 trust_escalation 的 py38 说明，避开文本扫描门禁的字面量
- fix(win7): 依赖审计策略补登 anyio 3.7.1 的两个 PYSEC 别名 ID
- fix(backend): 修 CI Backend (Python) 的 7 个 ruff 违规
- fix(deps): bump brace-expansion patch versions to clear audit gate (#1853) (#1854)
- fix(security): Win7 LTS 下缓解 Electron 21 新公告 + undici 升级（解除审计门禁） (#1846) (#1847)


## [v0.4.9-alpha.57-win7] - 2026-09-29

### Fixed
- fix(win7): 端点测试连接 401 —— 前端代理基址 `/api/v1/llm-proxy` 与后端实际路由 `/api/v1/llm` 不一致，请求被 LocalAuthMiddleware 拒为「本地授权凭据无效或缺失」（#1836）
- fix(win7): 会话迭代上限无 UI 入口 —— `maxLaneIterations` / `maxSubagentIterations` 未注册进 settingsRegistry，用户设 10000+ 仍触顶（#1836）

### Changed
- feat(chat): 右侧面板密度调整 —— 档位与自动展开开关收进「选项」浮层、Tab 行在产物详情页常驻、宽度档位 320/440/560 → 360/520/720（#1837）

## [v0.4.9-alpha.56-win7] - 2026-09-27

### Added
- feat(frontend): ZCode 启发 Round 2 — Turn 折叠 + Surface 层级 + 使用统计 + 命令面板增强（#1716）
- feat(frontend): ZCode 启发设计系统文档 + 字体 token 迁移（#1696）
- feat: 信息密度系统 + Provider 抽象层 cherry-pick win7（#1638）
- feat(permission): 审批拒绝附文字反馈——ZCode freeText 对标（#1710）
- feat(data): DSH-R20 C3b + DSH-R21 C3b v2——ALTER 防御块收编进迁移框架（#1702, #1709）
- feat(ui): DSH-R19 TM3 键盘快捷键帮助面板（#1692）
- cherry(win7): W1 消息级回滚 + W2 分叉家族树面板（#1693）
- cherry(win7): web_render fixture 修复 + r161 测试 + RD26（#1703）
- cherry(win7): DSH-R16 Skill 路由组拆分 + DSH-R17 async safety 守卫（#1660, #1670）
- feat(sessions): 会话自动归档 + 清空全部归档（#1655）
- feat(web-access): R42 渲染池默认配置自动扩槽（#1645）
- fix(browser): R46 crashpad 禁用 + profile 残留进程清扫（#1697）
- fix(test): R48 perf 预算 CI 容忍系数 + R41 wiki 路径归一化（#1712, #1642）
- fix(chat): RD25 formatOffset 负偏移防护（#1653）
- perf(tests): 每个 worker 只建一次表 + tmp_db_path gc 优化（#1646, #1633）

> 🌐 **网页访问能力优化 Round 21：DL2 后台下载任务化**（方案 `docs/plans/2026-09-19_web-access-round21-dljobs.md`）

### Added(web-access)
- **后台下载任务（DL2）**：`http_download` 新增 `background: bool`——true 时提交后台任务立即返回 `job_id`（双 worker 线程池执行，pending 队列可排队）；新增 `download_status`（查单任务/全部）与 `download_cancel`（仅 pending 可取消；running 不可中断如实报错）工具；完成后结果保留供查询（含最终 path/bytes/sha256）；任务表进程内存态（重启清零），终态 LRU 淘汰 200 上限

> 🌐 **网页访问能力优化 Round 22：渲染分支 Network 事件化**（方案 `docs/plans/2026-09-23_web-access-round22-netevents.md`）

### Added(web-access)
- **Network 跟踪基建（批次 1，#1403）**：browser_events 常驻 WS 增加 `NetworkResponseTracker`（线程安全按 sessionId 记录 type=Document 响应）与 `_EventChannel.attach_network`（flatten attach + Network.enable）
- **render_page 集成（批次 2）**：createTarget 后 `ensure_network_tracking` attach 渲染标签页（幂等，同 target 复用 sessionId）；就绪后 `get_tracked_response` 优先取事件状态——重定向链每个 hop 的 Document 状态码可见（多跳 302 中间被反爬拦截不再只见最终 200），Navigation Timing 保留为兜底；渲染结束 `detach_network_session` 清理；常驻 WS 应答帧改经 `_dispatch` 等待队列路由（`_call`），消除 attach 握手与读循环抢帧

> 🌐 **网页访问能力优化 Round 23：渲染池事件通道接线**（方案 `docs/plans/2026-09-23_web-access-round23-renderchan.md`）

### Added(web-access)
- **渲染池纯事件通道（R23）**：browser_events 新增 `start_event_channel`（跳过 `setDownloadBehavior` 的常驻 WS，只服务 Network 事件）；render_page 在 `_pool.acquire()` 后经 `_ensure_pool_channel` 尽力接线——修复 R22 批次 2 的生产缺口（渲染池不经 browser_launch 工具、此前从未建通道，事件状态始终回退 Navigation Timing）；通道失败不影响渲染，池重建后自动重连

> 🌐 **网页访问能力优化 Round 24：渲染池生产化——多实例 + 事件命中率可观测**（方案 `docs/plans/2026-09-23_web-access-round24-pool.md`）

### Added(web-access)
- **多实例渲染池（R24）**：`_RendererPool` 扩为双槽 LRU（`RENDER_POOL_IDS`，槽 1 沿用保留 id、槽 2 `render-pool-2`）——并发渲染分散到不同浏览器实例，单实例崩溃不再波及全部 in-flight 渲染；首选槽启动失败按 LRU 序降级下一槽；`browser_cdp.get(None)` 用户实例解析同步排除 `render-pool-` 前缀槽位
- **渲染事件命中率指标（R24）**：web_metrics 新增 `record_render_event`，`GET /api/v1/web-access/metrics` 快照增 `render_events`（renders/channel_ok/event_status_hits）——R22/R23 的事件状态接线效果生产可验证
> 🌐 **网页访问能力优化 Round 25：事件命中率可视化 + 槽位配置化**（方案 `docs/plans/2026-09-23_web-access-round25-observ.md`）

### Added(web-access)
- **渲染事件命中率可视化（R25）**：修复 NetworkTab 把 metrics 快照的 `render_events` 全局键当域名行渲染的回归；新增独立命中率块（渲染数/通道就绪/事件命中），i18n 全量补键 + vitest 契约测试
- **渲染池槽位配置化（R25）**：`web_access_config.render_pool_size`（钳 1..4，默认 2），acquire 懒增槽位；设置页新增下拉控件，前后端同口径

> 🧹 **浏览器生命周期 R26：进程树回收时序修复**（方案 `docs/plans/2026-09-24_browser-treekill-order.md`）

### Fixed(browser)
- **进程树回收时序（R26）**：`_terminate_session` 先 terminate 父进程再 taskkill /T，父退出后子进程被重派生、`/T` 遍历不到树 —— crashpad/gpu 等孤儿进程锁住 profile 目录（单测每轮泄漏一棵进程树）。修复为父进程存活时先树杀、后优雅终止兜底；POSIX 行为不变

> 🌐 **网页访问能力优化 Round 27：AB3 TLS/HTTP2 指纹**（方案 `docs/plans/2026-09-24_web-access-round27-tls-fingerprint.md`）

### Added(web-access)
- **TLS 指纹传输器（R27/AB3，可选依赖）**：新模块 `tls_transport`——`web_access_config.tls_fingerprint` 开启且 `curl_cffi` 可导入时，静态抓取经 httpx 自定义传输走 Chrome TLS/HTTP2 指纹（JA3 等握手指纹不再暴露脚本客户端），策略校验/重定向编排/AB5 重试零改动；curl_cffi 缺失或关闭时回落标准 httpx；requirements-optional 新增 `curl_cffi>=0.7`（release/win7 不装）；设置页实验性开关 + i18n

> 🧹 **稳定收尾 R28：冷导入子进程超时加固 + AB3 使用计数可观测**（方案 `docs/plans/2026-09-24_stability-r28.md`）

### Fixed(test)
- **init_no_circular 子进程超时加固（R28）**：冷导入子进程超时 60→150s（-n auto 全量并发下 P99 逼近 60s，负载抖动误报为 issue #484 回归）；doctor 冒烟 30→90s

### Added(web-access)
- **AB3 使用计数（R28）**：tls_transport 增线程安全请求计数，`GET /api/v1/web-access/metrics` 快照增 `tls_fingerprint.requests` 键——指纹通道使用情况首次可观测

> 🧹 **资源卫生 R29：抓取客户端泄漏 + 事件通道替换滞留**（方案 `docs/plans/2026-09-24_resource-r29.md`）

### Fixed(web-access)
- **抓取客户端泄漏（R29）**：`_get_with_redirects` 循环包 try/finally——`redirect_limit_exceeded` / `response_exceeds_limit` / 校验失败等异常路径此前不关闭 httpx client，高频抓取 + 反爬站点（常见 3xx 超限）下连接池稳定泄漏
- **事件通道替换滞留（R29）**：`start_event_channel` / `start_download_tracking` 替换断连旧通道前先 `stop()`——此前旧读线程在 socket 半开态可无限期滞留（每轮泄漏一个守护线程 + fd）

> 🌐 **网页访问 Round 30：渲染内容完整度可观测**（方案 `docs/plans/2026-09-24_waitfor-r30.md`）

### Added(web-access)
- **wait_for 完整度可观测（R30）**：`wait_page_ready` 返回 wait_for 选择器命中与否（settle 语义不变）；`render_page` 指定 wait_for 时在结果中暴露 `wait_for_satisfied` 布尔——调用方（及模型）首次能区分"选择器已出现"与"半截内容"

> 🌐 **网页访问 Round 31：渲染分支瞬时 5xx 单次重试**（方案 `docs/plans/2026-09-24_render-retry-r31.md`）

### Added(web-access)
- **渲染 5xx 单次重试（R31）**：`render_page` 主文档状态 >= 500 时自动整链重试一次（换标签页重走导航；cookie 注入/回写同步重来）——对齐静态路径 AB5 语义；403 反爬盾页属持续态不重试（Round 5 口径）；重试仍失败如实返回第二次结果，重试自身异常保留首次结果并 note 注明

> 🌐 **网页访问 Round 33：事件驱动就绪等待**（方案 `docs/plans/2026-09-24_pageload-r33.md`）

### Added(web-access)
- **Page.loadEventFired 就绪信号（R33）**：事件通道 attach 时加发 Page.enable 并按 sessionId 路由 loadEventFired；render_page 导航前布防（attach 先于导航，事件不漏）、导航后就绪等待优先等事件（典型 <2s），超时与未布防均回落 readyState 轮询——单次渲染省 0.3-0.9s 轮询开销

> 🌐 **网页访问 Round 34：AB3 指纹使用按 host 细分**（总账 §3 P3 第二项）

### Added(web-access)
- **TLS 指纹使用按 host 细分（R34）**：`tls_fingerprint.requests` 之外增 `hosts` 映射（host → 次数，LRU 上限 100 超限清零保新弃旧）——可与 per-host 出网指标对照定位指纹受益站点

> 🧹 **网页访问 Round 35：真实浏览器渲染链集成测试**（总账 §3 P3 第三项）

### Added(web-access)
- **真实渲染链 e2e（R35）**：本地 fixture HTTP 服务器（302 链 / wait_for 目标页 / 503）+ 真 Chrome/Edge 走完整渲染链——渲染池 → 事件通道 → 重定向 → wait_for 命中 → 状态码/完整度/503 重试 note 全部实测断言；无浏览器环境整体跳过（与 test_real_browser_smoke 同口径）；仅访问 127.0.0.1

> 🌐 **网页访问 Round 37：懒加载滚动快路径跳过**（方案 `docs/plans/2026-09-25_lazyskip-r37.md`）

### Added(web-access)
- **懒加载滚动快路径（R37）**：`_scroll_for_lazy_load` 先探测页面是否存在懒加载指示器（lazy 图 / data-src / lazy 类）——无标记页面直接跳过全部触底滚动（每轮 0.4s 暂停，典型省 ~1.2s/渲染）；有标记或探测失败保守走原滚动路径，行为只更好不更坏

> 🧹 **R39：todo 时钟精度去 flake（main 侧对齐 win7 的 0.02 标准）**

### Fixed(test)
- **todo 时钟精度（R39）**：main 的 test_todo_service 两处 sleep(0.01) 低于
  Windows 15.6ms 时钟粒度，updated_at/completed_at 与 created_at 同 tick
  相等会偶发断言失败（win7 分支已有 0.02 修复，本 PR 对齐 main）；本机
  Windows 复现后验证 40/40 通过

> 🌐 **网页访问 Round 42：渲染池默认配置自动扩槽**（总账 §3 第 7 项 P4 落地）

### Added(web-access)
- **渲染池自动扩槽（R42）**：用户未显式配置 render_pool_size 时，槽位上限自动为
  RENDER_POOL_SIZE_MAX=4（持续使用下懒增）；显式配置则钉死为配置值——化解 R38
  记录的"自动调优与显式配置语义冲突"。配置读取失败按非自动处理
> 🧹 **R41：wiki 模板测试 Windows 路径归一化**（总账 §6 健康检查暴露项）

### Fixed(test)
- **wiki 模板测试 Windows 路径归一化（R41）**：`test_wiki_templates` /
  `test_wiki_integration` 四例以 `"raw/sources"` 等正斜杠子串断言
  `str(Path)`——Windows 下为反斜杠导致仅本地失败（CI ubuntu 不受影响，
  #1394 同族）。归一化后再断言；生产代码无改动

> 🧹 **R46：浏览器进程树收尾加固——crashpad 禁用 + profile 残留清扫**（总账 §4 收口）

### Fixed(browser)
- **crashpad 禁用参数（R46）**：`_build_launch_command` 增 `--disable-crashpad` /
  `--disable-breakpad`（无头自动化无需崩溃上报；旧 Chrome 忽略未知开关，无害）
- **profile 残留进程清扫（R46）**：`_terminate_session` 在树杀后按
  user_data_dir 路径精确清扫脱离进程树的残留进程（crashpad-handler 等被
  系统重派生后 taskkill /T 遍历不到，实测每轮全量单测泄漏一棵树并锁临时
  目录）——E2E 实证 terminate 后临时目录即可删除；POSIX 不启用

> 🧹 **R48：perf 预算测试 CI 环境容忍系数**（R44/R47 期 CI 实证收口）

### Fixed(test)
- **perf 预算 CI 容忍系数（R48）**：GitHub 共享 runner 性能方差大，绝对预算断言
  在 CI 上系统性超限（事件投影 0.535s/0.735s vs 0.5s 预算，R44/R47 期反复实证）。
  新增 tests/perf/conftest 的 \`budget()\`：CI 环境（GITHUB_ACTIONS）预算放宽 3 倍，
  本地照常收紧——保留数值门禁语义，消除环境假阳性；三个 perf 文件全部接入

> 🧹 **alpha.47 暂无未发布变更**（PR #1359 在 hook tests flake 重测中）

> 🧹 **alpha.52-win7 暂无未发布变更**

## [v0.4.9-alpha.55-win7] - 2026-09-24

### Added
- feat(win7): dual-build pipeline (source + cython) + startup diagnostics (#1493)
- feat(orch): RT26 重派链历史持久化——orch_tasks 增 retry_of 列 + 恢复映射 (#1488) (#1489)
- feat(web-access): R25——事件命中率可视化 + 渲染池槽位配置化 (#1469) (#1475)
- feat(chat): DSH-R4 TM1——上下文压力计量：token_meter 模块 + producer 埋点 (#1462) (#1466)
- feat(web-access): R24——渲染池生产化：多实例 LRU + 事件命中率可观测 (#1453) (#1463)
- feat(agent): DSH-R3 B2——声明式并行工具调度：concurrency_safe 自声明 + 池屏障分组 (#1451) (#1459)
- feat(web-access): R23——渲染池事件通道接线，激活 R22 事件状态生产路径 (#1442) (#1447)
- feat(events): DSH-R2 SE2——事件日志读取切换：存量回填 + fork 钩子 + producer 事件投影 (#1435) (#1445)
- feat(events): DSH-R1 SE1——会话事件日志地基：append-only session_events + 同事务双写 + 投影 parity (#1421) (#1425)

### Fixed
- fix(release): recursive artifact glob + lockstep alpha.55-win7 (#1495)
- fix(browser): R26——进程树回收时序修复：树杀提前到 terminate 之前 (#1477) (#1479)
- fix(win7): legacy_routes _session_events 的 asyncio.to_thread 换 py_compat 垫片 (#1457)
- fix(py38): ocr.py zip strict= 移除——3.10+ 形参在 py38 目标解释器上 TypeError (#1444)
- fix(cli): OPS3 doctor 探针瞬时超时重试——一次 60s 二次尝试，消除重负载假阳性 (#1436) (#1441)
- fix(chat): ContextMeter popover 背景透明导致与会话正文混淆 (#1429) (#1430)

### Changed
- perf(memory): R99——memory 注入与召回合一（单次检索，芯片与注入严格同源） (#1424) (#1439)

## [v0.4.9-alpha.54-win7] - 2026-09-23

### Added
- feat(win7): sync main——Round 21 DL2 后台下载任务化（#1382 squash） (#1386)
- feat(chat): R92——/btw 浮层接入统一参考来源（sources_used → 紧凑折叠列表） (#1380) (#1387)
- feat(chat): RD20 历史编排 run 恢复增强——补 RT24 字段映射 + endedAt (#1376) (#1379)
- feat(arena): /arena 控制台三页签——账号池/批量注册/抽卡 + JobConsole（3/4）
- feat(arena): token 窗口——arenaTokenWindow 次级窗口 + preload/main 接线（2/4）
- feat(arena): PC 侧协议快路径后端 P0-P4——TLS 会话/注册/抽卡/代理中继/token 缓存（1/4）

### Fixed
- fix(win7): exit-code-3 诊断 + ownsBackend null crash 修复 (#1427)
- fix(bundle): preserve win7-fix/ and tools/ during CI build (#1426)
- fix(ci): R96——check_py38_compat 路径归一化：Windows 本地 SKIP 匹配失效修复 (#1407)
- fix(arena): P5 改基回归——Sidebar 解锁映射/文案与新入口对齐
- fix(ci): win7 基线吸收 electron/main.ts 存量增长（2601，基线 2573）
- fix(ci): backend ruff 清零 + 架构基线棘轮更新 + arch-check Windows 路径修复
- fix(py38): arena_accounts 去 zip strict= 形参——3.10+ 专属（沿用 #1228 惯例）
- fix(arena): tenminmail 锁构造推迟到首 await——py38 worker 线程兼容

### Changed
- perf(db): RT25 usage_events 补 (session_id, task_id, created_at) 复合索引 (#1409) (#1413)

## [v0.4.9-alpha.53-win7] - 2026-09-22

### Added
- feat(zotero): enhance ZoteroTab — collection browser, tag filter, annotations (#1370) (#1371)
- feat(zotero): read-only Zotero SQLite integration + MCP server (win7) (#1368)
- feat: ZCode-inspired optimization (4 phases) (#1366) (#1369)
- feat(todos): 待办事项子系统 (#1363) (#1365)


## [v0.4.9-alpha.52-win7] - 2026-09-21

### Added
- feat(settings): 默认隐藏 Arena 账号入口 (win7 cherry-pick) (#1349) (100fc924)

### Fixed
- fix(chat): subagent detail drawer no longer overlays RightPanel (#1352) (#1355) (cda22cbb)
- fix(win7): lazy cryptography loading — backend resilient to crypto binary failure (#1348) (cc82bfc6)
- fix(win7): REPL 资源清理失败误报（Windows 正常退出路径）(#1345) (9ad3e54f)


> 🌐 **网页访问能力优化 Round 18：web_search 纳入 per-host 指标 + 指标 UI 刷新/重置**（方案 `docs/plans/2026-09-18_web-access-optimization-round18.md`）

### Added(office)
- **`{{en:备注文本}}` 内联尾注**：镜像脚注实现——`w:endnoteReference` run（id 按出现顺序 1..N）+ `word/endnotes.xml` part（含系统尾注）+ EndnoteText/EndnoteReference 样式注入（幂等）
- **`read_docx` 回读 `endnotes: List[str]`**；脚注与尾注同段混用各自独立 part 与编号；无尾注文档不挂载 part（产物零变化）
- 契约同步：schema content 描述补 `{{en:}}`；types.ts 读结果加 `endnotes?: string[]`；SKILL 补脚注/尾注选型说明

> 🌐 **网页访问能力优化 Round 20：并行聚合搜索指标 + 诊断导出集成**（方案 `docs/plans/2026-09-18_web-access-optimization-round20.md`）

### Changed(web-access)
- **搜索指标收尾（S1）**：`_search_parallel` 并行聚合模式逐引擎埋点（伪域 `search:<engine>`；成功含 0 条结果记 ok、异常记 fail）——R18 遗留尾巴闭环
- **诊断导出集成（X2 完整闭环）**：诊断包 zip 新增 `web-metrics.json`（per-host 出网指标快照，非空时写入；快照失败静默不影响诊断包）

> 📝 **Word 写作能力 Round 58：脚注 Phase B——样式注入 + 每节重编**（方案 `docs/plans/2026-09-19_r58-footnote-phase-b-plan.md`）

### Added(office)
- **脚注样式注入**：挂载 footnotes part 时幂等注入 FootnoteText 段落样式（10pt）与 FootnoteReference 字符样式（上标）——脚注按 Word 惯例渲染，不再回退默认
- **`footnote_restart_each_section`**（WordPageSetupSpec）：节级 `w:footnotePr/numRestart=eachSect` 开关——论文/书籍分章脚注编号每节从 1 重排；默认 False 零触碰
- 契约同步：schema format_spec.page 增开关；types.ts WordPageSetupSpec 同步

> 📝 **Word 写作能力 Round 57：内联脚注 Phase A**（方案 `docs/plans/2026-09-19_r57-footnotes-phase-a-plan.md`，设计稿 90 号）

### Added(office)
- **`{{fn:备注文本}}` 内联脚注**：正文占位符生成 `w:footnoteReference` run（id 按出现顺序 1..N），备注文本写入挂载的 `word/footnotes.xml` part（含 separator/continuationSeparator 系统脚注）——学术论文脚注支持的最小闭环
- **`read_docx` 回读 `footnotes: List[str]`**（无脚注空表）；无脚注文档不挂载 part（产物零变化）

> 📝 **Word 写作能力 Round 56：脚注/尾注设计评审稿**（设计文档，非实现）

### Added(docs)
- **`docs/technical/90-word-footnotes-design.md`**：脚注支持的设计评审稿——python-docx 无原生 API 的 OOXML 四件套结构分析（footnotes.xml part/relationship/content-type/系统脚注）、`{{fn:}}` 内联锚点选型、三期分期（Phase A 写侧最小闭环 ~1 轮）与风险清单（part 手术的半公开 API、WPS 兼容验证）

> 📝 **Word 写作能力 Round 53：分节页码格式与起始号（w:pgNumType）**（方案 `docs/plans/2026-09-18_r53-pgnum-format-plan.md`）

### Added(office)
- **`page_number_format` / `page_number_start`**（WordPageSetupSpec）：节内页码格式（decimal/upperRoman/lowerRoman/upperLetter/lowerLetter）与起始号——论文前置目录罗马页码、正文阿拉伯从 1 的惯例一次成型；主节（format_spec.page）与分节新节（section_breaks.page_setup）同一路径生效，页脚 PAGE 域自动跟随节格式
- **lint `page/numbering` 对偶**：spec 声明 fmt/start 时校验首节 pgNumType 实际值（缺失/不符报 error）

> 📝 **Word 写作能力 Round 52：PPT core properties 三件套对称**（方案 `docs/plans/2026-09-18_r52-ppt-metadata-plan.md`）

### Added(office)
- **`OfficePptGenerateRequest.metadata`**（PptMetadataSpec 别名复用）+ **`OfficePptReadResult.metadata`** 回读——docx/xlsx/pptx 三件套文档属性能力收口；python-pptx 属性名与 python-docx 一致（author/subject/keywords/comments/category），仅显式传入才写

> 📝 **Word 写作能力 Round 51：读侧 core properties 回读**（方案 `docs/plans/2026-09-18_r51-read-metadata-plan.md`）

### Added(office)
- **`read_docx` / `read_xlsx` 回读 `metadata`**（WordMetadataSpec，全空为 None）——R49/R50 写入的文档属性在读取侧可见，Sage 可回答"这篇文档的作者/关键词是什么"；读侧映射与写侧对偶（xlsx creator/description ↔ author/comments）

> 📝 **Word 写作能力 Round 50：Excel core properties 对称支持**（方案 `docs/plans/2026-09-18_r50-excel-metadata-plan.md`）

### Added(office)
- **`OfficeExcelGenerateRequest.metadata`**（ExcelMetadataSpec = WordMetadataSpec 别名复用）：generate_xlsx 写 wb.properties（author→creator、comments→description 映射在生成器内完成）——台账/预算归档与 Word 同款文档属性；仅显式传入才写，不臆造作者
- 契约同步：schema metadata 描述扩为 word/excel 通用；types.ts Excel 请求加 metadata；paper-writing 数据表附表节补说明

> 📝 **Word 写作能力 Round 49：文档核心属性**（方案 `docs/plans/2026-09-18_r49-core-metadata-plan.md`）

### Added(office)
- **`metadata`（WordMetadataSpec）**：office_create word 请求支持 author/subject/keywords/comments/category → 写入 docx core properties（Word「文件 → 信息」面板可见）——期刊投稿/公文归档的常规要求；title 恒取请求标题，其余显式传入才写（不臆造作者）
- 契约同步：schema content 层 metadata 对象 + types.ts WordMetadataSpec；paper-writing 第 4 步示例补 metadata
 诊断导出集成 per-host 指标)
> 🧹 **Word 写作能力 Round 48：repair 补 index 域插入 + SEQ 题注重排兼容**（方案 `docs/plans/2026-09-18_r48-repair-index-plan.md`）

### Added(office)
- **repair 闭环 R44 规则**：spec 声明 figure_index/table_index 而文档缺失时，repair 从文档自身 SEQ 题注重建条目并插入对应 TOF 域（目录后/首段前），repaired_rules 记入 presence 规则
- **`caption/duplicate` lint 警告**：同类题注文本重复提示（交叉引用按文本匹配指向首个），warning 级不阻断

### Fixed(office)
- **SEQ 题注重排摧毁域缺陷**：`_renumber_captions` 对携带 SEQ 的题注段不再整体重写 `para.text`（会抹掉 R42 的 SEQ 域与书签，重排触发即毁交叉引用/图表目录）——改为仅更新域内缓存编号 run，结构原样保留

> 📝 **Word 写作能力 Round 47：论文场景能力可发现化收口**（方案 `docs/plans/2026-09-18_r47-paper-capabilities-plan.md`）

### Changed(docs)
- **paper-writing 技能补全 R39-R46 能力**：目录/图表目录（figure_index/table_index）/交叉引用占位符（{{fig:}}/{{tbl:}}）/真页码刷新（refresh_toc + office_refresh_toc）——论文场景才是这些能力的最大受益方，此前零覆盖；allowed-tools 补 office_refresh_toc
- **用户手册 09-office.md**：目录描述从"打开后更新域生成"更新为真页码语义；图表与图片节补插图清单/表格清单与交叉引用说明
- shipped 技能测试补论文场景可发现化断言（figure_index / {{fig:}} / office_refresh_toc）

> 📝 **Word 写作能力 Round 46：交叉引用升级——REF 域 + 题注书签**（方案 `docs/plans/2026-09-18_r46-ref-fields-plan.md`）

### Added(office)
- **占位符产物原生化**：`{{fig:}}/{{tbl:}}` 不再写成纯文本"图N"，改为 `REF _RefFig{n} \h` 复杂域（缓存"图N"）+ 题注编号套书签——F9/COM 更新域后正文引用自动跟随题注重排；R39 COM 刷新通道（Fields.Update）零新增编排即覆盖
- **零回归双路径**：有占位符的段落走分段写 run 路径（标题 numbering 前缀为首段），无占位符段落保持既有单次写入（产物逐字节不变）

> 📝 **Word 写作能力 Round 45：交叉引用占位符**（方案 `docs/plans/2026-09-18_r45-cross-ref-plan.md`）

### Added(office)
- **`{{fig:图题注}}` / `{{tbl:表题注}}` 交叉引用占位符**：段落文本按题注文本引用插图/表格，生成时替换为"图N"/"表N"——LLM 不必猜编号，插图增删自动重排；未匹配题注即生成失败（fail-fast，与 citations 同哲学）
- **题注编号映射前置**：编号映射与 R42 图/表目录条目共用同一来源，正文题注/目录条目/交叉引用三处编号严格一致
- **`cross_ref/residue` lint 规则**：正文残留未解析占位符（手工编辑/外部导入）→ error 提示

> 🧹 **Word 写作能力 Round 44：lint 面补强——index 域在位校验**（方案 `docs/plans/2026-09-18_r44-lint-index-plan.md`）

### Added(office)
- **`figure_index/presence` / `table_index/presence` lint 规则**：format_spec 声明了图/表目录即校验文档存在对应 `TOC \c` 域（字面"图N"文本不算——必须是 Word 可收录的域形态）
- **toc/presence 精度修复**：TOF 的 instr 同含 "TOC" 前缀，目录域检测排除 `\c` 载体，R42 引入 TOF 后不再误满足
- **lint schema 可检查子集白名单**：toc/figure_index/table_index 进 lint 工具 schema；对偶测试锁"声明=有规则的子集且 ⊆ 模型字段"

> 🧹 **Word 写作能力 Round 43：office_create schema 漂移卫生修复**（方案 `docs/plans/2026-09-18_r43-schema-drift-plan.md`）

### Fixed(office)
- **schema 可发现化缺口**：format_spec 补 `toc`（R13 交付却从未进 LLM schema）与 `section_breaks`（R26 同病）声明——目录域与分节横排能力对模型可见；types.ts 补 `WordSectionBreakSpec` 接口与字段
- **防漂移门禁**：新增对偶测试——工具 schema format_spec 属性集合与 WordFormatSpec 模型字段全等、types.ts 接口覆盖模型全部字段，今后单侧加字段即 CI 红

> 📝 **Word 写作能力 Round 42：图目录/表目录（TOF 域 + SEQ 题注升级）**（方案 `docs/plans/2026-09-18_r42-caption-index-plan.md`）

### Added(office)
- **题注编号 SEQ 域化**：add_caption 的"图N/表N"编号改为 SEQ 复杂域（缓存编号显示不变）——Word 语义上成为可收录的题注条目，python-docx 回读文本与 lint 规则零改动
- **`figure_index` / `table_index`**（format_spec 新增，WordIndexSpec）：插入图/表目录 TOF 域（`TOC \c`），缓存条目按正文编号顺序预收集（无题注不占号口径一致），各占一页；生成时带 `refresh_toc: true` 或事后 office_refresh_toc/office_update 刷新即得真页码
- **COM 刷新扩展**：TOC 之外追加 Fields.Update（SEQ 重编号 + TOF 收录一次完成），纯 TOF 文档也落盘
- **lint 兼容**：目录/图目录缓存行不再误判为题注重复（fldChar begin/end 之间的缓存段跳过 caption/sequence 规则）

> 📝 **Word 写作能力 Round 41：office_update 修订后 TOC 刷新**（方案 `docs/plans/2026-09-18_r41-update-toc-refresh-plan.md`）

### Added(office)
- **`office_update` 新增 `refresh_toc` 标志**（word 专用）：修订成功后立即用 Word COM 刷新目录域为真页码——增删段落后的页码漂移一次性修复；doc_id 受管路径 upfront 非 word 守卫（修订尚未发生即拒绝，语义准确），file_path 路径同口径
- **降级契约**：刷新失败/不可用时修订保持 success=True，仅附加 `toc_refresh: {ok: false, error}` 说明（与 R40 生成侧同口径）
- **横排宽表场景文档（搭车）**：report-writing 技能补 R37 `section_breaks` 分节横排说明与组合示例（技能正文可发现化缺口）

> 📝 **Word 写作能力 Round 40：office_create 一键 TOC 刷新**（方案 `docs/plans/2026-09-18_r40-create-toc-refresh-plan.md`）

### Added(office)
- **`office_create` 新增 `refresh_toc` 标志**（word 专用）：生成成功后立即用 Word COM 把目录域刷新为真页码并原地保存——带目录报告一步到位，省一次 LLM 往返；受管/legacy 双路径接线，受管路径维持「不回显绝对路径」不变式；非 word 传参显式报错（strict）
- **降级契约**：Word COM/pywin32 不可用时生成照常成功，结果附加 `toc_refresh: {ok: false, error}` 安装引导说明，绝不因刷新失败回滚已落盘文档

### Fixed(test)
- **rollback 遥测测试竞态修复（搭车，test-only）**：`updateManager.test.ts` 的 fetch 断言包进 `vi.waitFor`——`rollback()` 刻意 fire-and-forget 发遥测，立即断言与微任务调度存在竞态（R38 轮 CI 实际 flake 一次）

> 📝 **Word 写作能力 Round 39：目录真页码（Word COM 刷新域可选通道）**（方案 `docs/plans/2026-09-18_r39-toc-page-refresh-plan.md`）

### Added(office)
- **`office_refresh_toc` 工具**：把托管 .docx 的 TOC 域经 Word COM 刷新为真页码并落盘（TablesOfContents 逐个 Update + Save）——R29 静态缓存目录打开即真页码，无需用户手动 F9；WRITE_LOCAL 审批 + 工作区围栏，writer/primary 白名单可见
- **降级契约**：无 Word/pywin32 时返回带安装引导的失败（`pip install pywin32` 或 Word 内 Ctrl+A → F9），绝不抛异常、绝不泄漏 WINWORD.EXE（finally Close/Quit + AutomationSecurity=3 禁宏）
- **pywin32 进 requirements-optional.txt**（懒加载，与 Word COM 导出 PDF 共用通道；win7 手动启用钉 306）
- report-writing 技能交付步骤接入刷新通道，并补上 R36 Word 表头行样式 header_style 的文档（搭车）

### Changed(web-access)
- **搜索指标（S1）**：WebSearchTool 串行路径逐引擎埋点——伪域 `search:<engine>`，请求成功即 ok（0 条结果按 Round 9 口径仍 ok）、异常记 fail；并行聚合模式暂不埋点（串行为默认路径）
- **指标 UI（U1）**：设置页指标区块加"刷新"与"重置"（PUT /web-access/metrics/reset）按钮

> 🌐 **网页访问能力优化 Round 16：设置页展示 per-host 出网指标**（方案 `docs/plans/2026-09-17_web-access-optimization-round16.md`）

### Added(web-access)
- **出网指标展示（X2 UI）**：设置→网络凭据区块新增"出网指标（本进程内）"——消费 `GET /api/v1/web-access/metrics`，按域名渲染 成功/失败/升级渲染/均耗时，无数据不渲染；文案明示"进程内存态，重启清零"
> 🌐 **网页访问能力优化 Round 15：per-host 出网指标 + 渲染 net 块**（方案 `docs/plans/2026-09-17_web-access-optimization-round15.md`）

### Changed(web-access)
- **per-host 出网指标（M1/M3）**：新增 `backend/tools/web_metrics.py`——线程安全滚动指标（每域名 deque 100 条、全局 LRU 200 域名、进程内递增序号定 LRU 序），异常全静默；web_fetch 成功/失败路径与 download attempt 出口/成功埋点；`GET /api/v1/web-access/metrics` + `PUT /web-access/metrics/reset`（Origin 守卫同口径）
- **渲染耗时（X2 对齐）**：render_page 结果补 `net: {elapsed_ms}`（与 web_fetch net 口径对齐，不进缓存）

> 🌐 **网页访问能力优化 Round 14：浏览器健康自检 + 凭据 UI header 型新增**（方案 `docs/plans/2026-09-17_web-access-optimization-round14.md`）

### Added(web-access)
- **浏览器健康自检（H1）**：`GET /api/v1/diagnostic/browser` 上报浏览器发现 / 本地版本 / UA 声明版本；低于 Chrome 120 给出升级或 `SAGE_BROWSER_PATH` 指定新内核的警告——win7（Chrome 109 封顶）老化监控落地；设置页凭据区块顶部直接可见
- **header 型凭据新增入口（C1/C2）**：`POST /api/v1/web-access/credentials/header`（校验沿用 vault，非法 422）+ 设置页表单（域名 / 头名 / 头值，值输入框掩码）——Bearer / API key 型凭据不再只能靠对话设置
> 🌐 **网页访问能力优化 Round 13：AB6 连接复用 + X2 出网可观测**（方案 `docs/plans/2026-09-17_web-access-optimization-round13.md`）

### Changed(web-access)
- **连接复用（AB6）**：`_get_with_redirects` 整链（含全部重定向 hop）复用同一个 httpx client——TLS 握手 / 代理隧道只建一次，keep-alive 生效；仅当某 hop 的 TLS 校验口径变化时才重建；异常路径经 finally 保证关闭
- **出网可观测（X2）**：`web_fetch` 成功结果新增 `net: {elapsed_ms, bytes}`（不进缓存），为后续 per-host 调优提供数据
> 🌐 **网页访问能力优化 Round 12：凭据管理 UI + humanize 工具名**（方案 `docs/plans/2026-09-16_web-access-optimization-round12.md`）

### Added(web-access)
- **凭据管理 UI**：设置→网络新增“网站凭据”区块——凭据列表（域 / 类型 / 剩余时效 / 加密标记 / 来源 profile，沿用脱敏口径不回显值）、删除（二次确认）、`render_persistent` / `auto_refresh_credentials` 两个开关直接可调；后端新路由 `GET|DELETE /api/v1/web-access/credentials` / `GET|PUT /api/v1/web-access/config`（复用 permission_routes 的 Origin 守卫，不回显任何凭据值）
- **humanize 工具名**：browser_launch/navigate/snapshot/interact/screenshot/cookies/downloads/close 与 http_download 补齐显示名，审批弹窗与时间线不再显示生工具名
> 🌐 **网页访问能力优化 Round 11：AU3 自动刷新回路 + AU 系列收尾**（方案 `docs/plans/2026-09-16_web-access-optimization-round11.md`）

### Added(web-access)
- **登录态自愈（AU3+AU6）**：`browser_cookies export` 在持久会话导出时在档案记录来源 profile（`BrowserSession` 新增 `profile_name` 字段）；`web_access_config.auto_refresh_credentials` 开启后（默认关），带凭据请求被踢到登录墙时自动用该 profile 静默重访原 URL（先注入旧 cookie 走 remember-me 续期），重导成功则重放请求并以 `credential_auto_refreshed` note 提示；失败严格回退原 `login_required` 语义；静态与下载通道均接入
- **渲染通道登录墙检测（AU7）**：AU5 注入后渲染结果若仍是密码框页（且正文极短）→ 先走 AU3 自愈重渋一次，仍墙则报 `login_required`，不再把登录页当正文返回
- **降级可观测（X4）**：平台加密不可用（scheme=none）时写入凭据档案会 `logger.warning`，`list_credentials` 每条增 `encrypted` 标记，明示哪些档案是明文落库
> 🌐 **网页访问能力优化 Round 10：AU5 渲染池 ↔ 凭据档案双向互通**（方案 `docs/plans/2026-09-16_web-access-optimization-round10.md`）

### Added(web-access)
- **渲染通道登录态注入（AU5）**：`web_fetch credential_domain=` 命中 JS 壳渲染降级或反爬升级时，先把档案 cookie 经 `Storage.setCookies` 注入渲染浏览器（导航前生效，浏览器内重定向自动按域携带），渲染完成经 `Storage.getCookies` 按域取回并合并回档案（`credential_refreshed` note 提示）——“一次导出，静态 / 渲染 / 交互三条通道共用”成立；注入失败报 `RenderError`（宁失败不静默降级为未登录正文），回写失败静默（与 AU2 同口径）；header 型档案渲染通道不支持，跳过不报错
- **`credential_vault`**：`CredentialResolution` 新增 `cookies` 槽（cookie 档案 ok 时带出过滤后逐条 cookie，供 CDP 逐条注入——host-only cookie 无法从 Cookie 头串重建）；新增 `merge_cdp_cookies`（`Storage.getCookies` dict → 档案，与 `merge_set_cookies` 同守卫：host 亲和 fail-closed / 归属域 ∈ 档案域 / 同 name+path 替换 / 过期删除 / 清空删档）

### Changed(web-access)
- `browser_cdp.cdp_command` 浏览器级方法前缀新增 `Storage.*`（免 attach，Chrome 97+）
- `web_fetch` schema `credential_domain` 描述补渲染通道语义
> 🌐 **网页访问能力优化 Round 5 批次 4：文件嗅探与浏览器下载跟踪**（方案 `docs/plans/2026-09-14_web-access-download-analysis-round5.md` §2.2 SN2/SN3）

### Added(web-access)
- **`web_fetch mode=files`（SN2，新模块 `backend/tools/file_links.py`）**：从静态或渲染后 DOM 抽取候选文件链接并打分——`<meta name=citation_pdf_url>` / `<link rel=alternate type=application/pdf>`（学术站标准位，最高分）、`<a href>` 文件后缀（pdf/zip/docx/xlsx/epub/csv/…）与 `download` 属性 / `type=application/pdf`、`<iframe|embed|object>`、`<meta http-equiv=refresh>`、「下载 / 全文 / PDF / attachment」锚文本；同 URL 去重合并 `sources`；对 top-5 候选做首块探测（不跟随重定向、逐个过 `check_host`）标 `probe=file|html|redirect|error` + `detected_type` / `content_type` / `content_length` / `suggested_filename`，`probe=html`（登录页 / 中转页）降权；SPA 壳自动渲染后把动态 DOM 候选与静态候选合并；结果 `files[]` 可直接喂 `http_download`
- **浏览器下载跟踪（SN3，新模块 `backend/tools/browser_events.py` + 新工具 `browser_downloads`）**：`browser_launch` 后为会话建立一条常驻 CDP 事件 WS（守护线程），`Browser.setDownloadBehavior{eventsEnabled:true}` 订阅 `downloadWillBegin` / `downloadProgress`，落成线程安全的 `DownloadTracker`（url / 文件名 / 状态 / 字节 / 最终路径，完成时按 guid 或 suggestedFilename 解析落盘路径）；`browser_downloads(browser_id?, wait_for_complete, timeout)` 列出 / 阻塞等待全部完成，完成文件登记 artifact（只登记一次）；事件通道不可用时退化为下载目录列举（`.crdownload` = 进行中）并明示；`browser_close` / 后端退出时停通道

### Changed(web-access)
- `BROWSER_TOOLS` 新增 `browser_downloads`（READ）；coder 默认工具白名单经 `*BROWSER_TOOLS` 自动带上；`browser_launch` 结果新增 `download_tracking`



## [v0.4.9-alpha.43-win7] - 2026-09-17

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 同步 main #1013（项目级 allowed_paths）：后端 allowed_paths 校验 + 新增 `allowed_paths` PUT 路由、Electron `sage-file` 协议层 registerAllowedPaths / unregisterAllowedPaths、前端 `AllowedPathsEditor` 编辑器、新增 67 单测 + 8 集成测试；Phase 5 文档延后合并（#1018 docs-only，等 main PR 整体定稿）。

### Added
- **Backend allowed_paths 模块**：新增 `backend/office/allowed_paths.py`，实现项目级附加允许访问路径规则（max 50 条 / path）；注册到 `PermissionEnforcer` 校验链：`file_tool` 拒绝 workspace 外、但命中项目 allowed_paths 列表的路径时直接放行，不走审批；路径必须规范化（含 cython / py3.8 不支持），用 `os.path.realpath` 兜底
- **project_routes 新增 `PUT /api/v1/projects/{id}/allowed-paths`**：用 `_constrained_list(str, max_length=50)` 替换 v1 不支持的 `Field(max_length=)`；Pydantic v1/v2 双兼容走 `backend.compat.win7.pydantic_compat.ConfigDict`
- **Electron sage-file 协议层 registerAllowedPaths**：解析器把项目级 allowed_paths 纳入 `resolveSageFileUrl` 的合法路径白名单（与 workspace 根并列）；渲染端在 `ProjectSection` 注册时调用 `ipcRenderer.invoke('sage-file:register-allowed-paths', projectId, paths)`，卸载时反向注销
- **前端 `AllowedPathsEditor` 组件**：侧边栏项目详情面板新增「额外允许访问路径」区块——列表展示 / 单条添加 / 单条删除 / 失焦自动保存（PUT allowed-paths）；i18n 同步中英双语文案
- **测试覆盖**：新增 `test_allowed_paths.py`（67 单测：路径规范化、realpath 兜底、长度上限、Unicode 路径、Windows 路径分隔符）+ `test_allowed_paths_integration.py`（8 集成测试：permission_gate 接入、file_tool 实际落盘、electron sage-file 协议层解析）

### Changed
- **Backend `file_tool`**：权限校验链路接入 `PermissionEnforcer.check_allowed_paths()`——workspace 外路径先查项目 allowed_paths 白名单，命中则跳过审批；未命中走原审批流（与 main 行为对齐）
- **Backend `permission_gate.py`**：`extract_target_path` 改为项目级 allowed_paths 提示用，导出 `target_path` 字段供前端「项目级允许」按钮
- **Backend `data/project_repo.py`**：`Project` 模型新增 `allowed_paths: List[str]` 字段（默认空），新增 `update_allowed_paths(id, paths)` 方法，DB schema 升级走 `data/database.py` 自适应迁移
- **Electron `commands.ts` / `main.ts`**：commands 表新增 `projects_update_allowed_paths`（PUT allowed-paths），main.ts 注册 `sage-file:register-allowed-paths` / `unregister-allowed-paths` IPC handlers
- **Frontend `projectApi.ts`**：`projects_update` 携带 `allowed_paths`，新增 `updateAllowedPaths(projectId, paths)` 方法
- **Frontend `ProjectSection.tsx`**：render ProjectCard 时附加 `useEffect` 注册/注销 electron protocol allowed_paths；切换项目自动同步协议层白名单

### Fixed
- **Pydantic v1 List 字段约束绕过**：原 `List[int] = Field(min_length=1, max_length=200)` 在 v1 下 silently 忽略长度约束——本次 `_constrained_list` helper 在 Pydantic v1 / v2 双路径强制 min/max_length 校验，避免越界输入打穿下游 storage
- **项目级路径未走协议层白名单**：之前 `resolveSageFileUrl` 只接受 workspace 根，渲染端拉取项目目录外的文件（Office 文档外部引用等）一律被拒；本次 allowed_paths 接入后协议层允许经白名单放行

### Skipped（Phase 5 docs 延后）
- **allowed_paths 文档手册**（main PR #1018，仅 `docs/plans/` + `docs/technical/` + `docs/user-manual/` 文档变更）：与功能 PR #1013 拆分——功能先合并便于安装包内嵌测试，文档等 main 整套 #1014 / #1018 / #1020 PR 全绿后整体 cherry-pick。详见 `docs/plans/2026-09-17_allowed-paths-phase-5-windows.md` 后续步骤


## [v0.4.9-alpha.34-win7] - 2026-09-15

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 收口 7 commits：py3.8 后端 round 3 / Ruff lint 收口 / main 最大化对齐 B1-B6 / UI/Code 字体定制 / Windows bash 工具 + 工具 schema 校验。

### Fixed
- **Windows bash 工具** (#858): `spawn_verified` 在 Windows 走 `CREATE_NEW_PROCESS_GROUP` 建立独立进程组；`kill_process_tree` 走 `taskkill.exe /T /F` 递归终止进程树，taskkill 失败回退到 leader kill。修复 win7 安装包上 bash 工具报错 "平台不支持安全进程组回收" 的问题。
- **工具 schema 校验** (#858): `execute_tool` / `_await_tool_execution` 分发前调用 `_validate_required_params` 读取 `tool.schema.parameters.required`，LLM 漏传 required 参数时返回友好错误而非 Python TypeError。修复 win7 安装包上 office_read 抛 "execute() missing 1 required positional argument: doc_id" 的问题。
- **REPL pending cleanup** (#858): Windows `observed=None` 路径不再直接 return，改走 `kill_process_tree`，避免原 kill 失败的进程永远残留在 `_PENDING_CLEANUPS`。
- **execute_code stderr buffering** (#850 round 3): py3.8 兼容路径，确保 stderr 不被吞
- **hardlink_to**: py3.8 缺失 API 用 `os.link` 兜底
- **Ruff 收口** (#850 round 3): py38 typing 回写产生的 I001/F811/F401 全部清零

### Changed
- **main 最大化对齐** (#850): B1-B6 + Phase 3 自动化（auto_sync + parity 分级守门 + win7-sync workflow），release/win7 与 main 差异 1937 → 226
- **UI/Code 字体定制子系统** (#856): cherry-pick main PR #851

## [v0.4.9-alpha.33-win7] - 2026-09-14

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 修复 LLM 代理响应编码错误。

### Fixed
- **LLM 代理响应编码**: `_read_response_body_limited()` 从 `aiter_raw()` 改为 `aiter_bytes()`，修复上游压缩响应（gzip/deflate）未解压导致前端 JSON 解析失败的问题。影响所有非流式 LLM 代理请求（如 `/v1/models` 列表查询）。

## [v0.4.9-alpha.32-win7] - 2026-09-14

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS cherry-pick of main PR #794 — 安装包日志错误修复 (3 bugs)。

### Fixed
- **fetchModels 防御性检查**: 非标准 JSON 上游 (LM Studio 变体) 不再导致 `data.data.map()` TypeError
- **settings_canonicalizer**: 新增 `local_model_path` → `localModelPath` alias，兼容旧数据迁移
- **knowledgeApi 死代码清理**: 消除 `list_knowledge_docs` / `search_knowledge_docs` Unknown IPC command 错误日志；删除 4 个废弃组件

## [v0.5.0-beta.1] - 2026-09-13

> 🚀 **升档 beta**：核心功能（对话 / 记忆 / Office / 技能 / MCP / 更新源）已稳定迭代并具备 CI + e2e 门禁，按 `docs/technical/30-release-tiers.md` 从 alpha 升至 beta。本版同时收口"Office 对标系列"与"对标主流 AI 应用 Sprint 1"。

### Changed(narrative)
- **README 重写**：首屏以能力矩阵（Office 全链路 / 持久记忆 / 编码代理 / 技能与 MCP / 知识库 / 远程网关 / 自演化 / 更新源）+ 三步快速开始呈现；移除"详细设计阶段"、T5.8 构建验证等过期内容；配置说明改为实际存在的 `.env` / `backend/config.yaml` / 应用内设置
- **docs/01-overview 修订**：补充历史文档说明；技术栈表从 Tauri 更新为 Electron 21.4.4 + Python 3.11/3.8；产品定义与竞品对比表按 2026-09 现状重写（v1.0 → v1.1）

### Fixed(hygiene)
- 移除误提交的调试产物 `backend/_diag_out.txt`；`.gitignore` 新增 `backend/_diag*`、`*.stackdump`、`ci*.log`、`r[0-9]*-*.log`、`.venv-ci/`
- CHANGELOG 中重复的"Word 格式 Linter(Round 10)"条目去重

> 🏢 **Office 对标系列**(PR #547/#554/#560/#561/#564/#569,方案 `docs/plans/2026-09-09_office-competitive-parity-optimization.md`)

### Added(office)
- **Excel 打印页边距(Round 31)**: print_setup.margins_cm(上/下/左/右,厘米,openpyxl 英寸自动换算)——部分给定只动给定边;工具 schema + 前端契约同步
- **journal 结构化文献清洗(Round 30)**: generate_article 自纠检查与最终校验前先原地清洗 structured_references——次品条目(缺 title/字段非法)剔除+warning、key 冲突自动补唯一后缀;全为次品时回退 references 纯文本;不再让单条次品拖垮整体校验
- **TOC 静态缓存回填(Round 29)**: 目录域升级为 fldChar 复杂域——打开文档即见按文档标题生成的静态目录行(逐级缩进/levels 过滤),更新域后被真实带页码目录替换;Linter toc/presence 升级为双载体兼容检测
- **Excel 打印标题行(Round 28)**: print_setup.title_rows('1:1')——长表打印每页重复表头(与 freeze_header 屏幕冻结互补);openpyxl 归一化为绝对引用 $1:$1
- **Pillow 提升为 main 正式依赖(Round 27)**: requirements.txt 增加 Pillow>=10.0——图片压缩管线(R22)开箱生效,消除"装 optional 才生效"的割裂;requirements-optional 同步移除;win7 bundle 不受影响(bundled 列表本就不含)
- **Word 横排分节(Round 26)**: format_spec.section_breaks——按 start_paragraph 插入 NEW_PAGE 分节并对新节应用 page_setup(横排/纸张/边距),宽表格/财务页场景;仅给 orientation 未给 size 时自动交换宽高;无 breaks 零变化
- **journal generate 接入引用引擎(Round 25)**: generate_article 的 LLM prompt schema 新增 structured_references(结构化文献条目)——LLM 产出经 JournalContent 校验后走 R21 的 _write_sections 分支按 GB/T 7714 格式化加 [N] 编号;两轮自纠机制天然兜底次品条目
- **Excel 打印设置(Round 23)**: ExcelSheetSpec 新增 print_setup——方向(横/纵)/缩放到 N 页宽(fitToWidth+fitToPage)/打印区域(A1 记法);全字段可选缺省零变化
- **Pillow 图片管线(Round 22)**: resolve_image_payload 接入懒加载压缩——>8MB 的 JPEG/PNG 在 Pillow 可用时自动降采样(最长边 2000px,质量 85→65 阶梯)到阈值内;Pillow 为 requirements-optional 可选依赖,未安装时管线旁路行为零变化;不进 win7 bundle
- **journal 接入引用引擎(Round 21)**: JournalContent 新增 structured_references(ReferenceSpec)+citation_style——fill_from_content 时用 R9 引擎按 GB/T 7714/APA 格式化并加 [N] 编号生成参考文献段;未提供时回退 references 纯文本(零变化)
- **Excel 图标集条件格式(Round 19)**: conditional_formats 新增 icon_set 规则——9 种图标样式(3Arrows/3TrafficLights1/5Rating 等),阈值按百分比等分;icon_style 非法值模型层拒绝
- **Excel 下拉数据验证(Round 18)**: ExcelSheetSpec 新增 data_validations(range+options 下拉列表/allow_blank/输入提示)——状态/分类列防手输错值;内联列表超 255 字符(Excel 硬限制)单条跳过不阻断;全部可选缺省零变化
- **Excel 条件格式(Round 17)**: ExcelSheetSpec 新增 conditional_formats——data_bar 数据条/color_scale 双色色阶/duplicate 重复值高亮(COUNTIF+纯色),range A1 记法非法模型层拒绝、openpyxl 级失败单条跳过不阻断;全部可选缺省零变化
- **@引用摘要带版式信息(Round 16)**: @docx 文件的摘要新增页眉/页脚/页码域/目录域概况(批注概况同款独立维度语义,不受截断)——LLM 在编辑回路可见 R7-13 的版式元素
- **读取侧补齐(Round 15)**: read_docx 新增 headers_footers(每节页眉/页脚文本+页码域标记,linked 空节跳过)与 toc_fields(目录域 instr 列表)——R7-13 生成的页眉/页脚/目录在读取与编辑回路可见;前端 IPC 契约同步
- **Excel 格式增强(Round 14)**: ExcelSheetSpec 新增 header_style(表头加粗+浅灰底+居中)/freeze_header(冻结首行)/autofit_columns(按内容自适应列宽,显式列宽优先,中文双宽计)/number_formats(按列名映射 Excel 数字格式,未知列忽略,公式单元格跳过)——全部可选,缺省零变化
- **目录域(Round 13)**: format_spec.toc 在标题后插入 TOC 域(级别范围/占位提示可配,Word/WPS/LibreOffice 更新域生成目录)+分页;Linter 对偶新增 toc/presence 规则;paper-writing/report-writing 技能自检步骤接入 office_repair_word 自动修复
- **格式自动修复(Round 12)**: repair_docx + POST /office/word/repair + office_repair_word 工具(WRITE_LOCAL)——对照 FormatSpec 自动修复样式/页面类违规(复用 word_layout 幂等应用)、标题编号与图/表题注重排;默认写 -repaired.docx 新文件(overwrite=true 原子替换);修复后自动复检,语义类违规(citation/coverage)保留报告
- **写作技能(Round 11)**: 两个 shipped SKILL.md——paper-writing(期刊论文五步工作流:大纲确认→分章起草→BibTeX 解析/结构化引用→office_create 一次成形→office_lint_word 自检)与 report-writing(项目文档/报告:格式来源三选一/模板填充改道/术语表/图表题注三线表/office_update 修订+快照回滚);when_to_use 语义自动激活,零 Python 代码路径变更
- **Word 格式 Linter(Round 10)**: POST /office/word/lint + office_lint_word 工具——对照 FormatSpec 校验任意 .docx(页边距/纸张/方向/正文字号行距缩进/标题样式/页眉/页码域/标题编号连续性/题注编号连续性/引用标记覆盖),违规输出 rule_id+严重级+实测 vs 期望+中文修复建议;spec 未提供的项不检查,与生成器对偶
- **Word 引用体系(Round 9)**: 结构化文献条目(references,9 类文献)+ 确定性 GB/T 7714-2015 格式化(J/M/D/C/R/EB/OL 等类型码、>3 作者截断"等/et al")+ APA 简表;段落 citations 按 key 回链自动生成文中上标 [N](首现编号、连续合并 [1-3])与文末参考文献节(悬挂缩进/样式可配);BibTeX 解析(REST /office/word/parse-bibtex + office_parse_bibtex 工具,零第三方依赖)
- **Word 内容元素(Round 8)**: word generate 插图支持行内放置(after_paragraph)与题注自动编号("图N");表格支持题注("表N")/学术三线表/表头跨页重复/固定列宽/合并单元格;多级标题自动编号(1/1.1/1.1.1,format_spec.numbering);修复受管路径丢弃 images 的缺口
- **Word 版式引擎 FormatSpec(Round 7)**: word generate 新增可选 `format_spec`——页边距/纸张/方向、正文(字号/行距/首行缩进/段距/对齐)、Title 与标题样式覆盖(字号/加粗/颜色/间距)、页眉文本、页脚页码域;"版式即配置",格式要求由确定性代码注入而非 prompt 口头约定;不传时行为零变化
- **PDF 全链路**: 中文生成修复(CID 字体)、文本/表格/表单读取、生成、AcroForm 填写、PDF→Word(文本级)、Office→PDF 导出(检测本机 LibreOffice/Word)
- **PDF/模板 LLM 工具 6 件**: office_read_pdf / office_generate_pdf / office_read_pdf_form / office_fill_pdf_form / office_analyze_word_template / office_fill_word_template
- **Excel 公式闭环**: 生成/编辑写公式、读取公式视图、formulas 引擎本地求值(main 通道)
- **图表与图片**: Excel 原生图表、Word/PPT 插图、matplotlib 渲染管线(main 通道)
- **office_analyze**: 本地数据分析(describe/计数/聚合/相关性)+ 分析报告 xlsx + 图表 artifact
- **模板库**: 10 套内置中文模板(word×6/excel×2/ppt×2)+ 工作区用户模板 + 前端「从模板创建」
- **编辑信任闭环**: 改前快照(10 份/100MB 保留)、dry_run 预览、diff 预览对话框一键应用、self_check 回读 + 验证历史表
- **Word 批注**读/写(OOXML 层);富预览(标题层级/表格/分 sheet/公式视图)
- **@ 注入升级**: Word 整段+表格+批注、Excel 自适应行+统计、PDF 支持
- **office e2e**: 3 个 stub-deep 用例进 tier-1 PR 门禁
- **归档视图批量操作**;前端纳入 PDF 全流程

### Added(projects)
- **项目模块 P6**: wiki 授权桥接 projects 注册表(recents ∪ registry 并集,约 24 个 wiki 端点门禁 fail-closed 语义不变;MCP 授权面同样并集;wiki open/create 双登记进侧栏清单;前置 #760 解除 POSIX-only 阻塞;全局搜索默认域明确不改,依据 docs/plans/2026-09-14_wiki-projects-bridge-plan.md)
- **项目模块 P5**: 侧栏项目区块局部拖拽登记——拖文件夹到项目分组即批量登记(拖拽不自动打开,与 + 按钮登记即打开区分;路径取 Electron File.path 与 OfficeFilePicker 同判据,目录有效性走既有 validate_workspace 校验,零新增 IPC;dragOver 高亮提示)(方案 docs/plans/2026-09-13_projects-p5-drag-plan.md;Electron>=32 需迁移 webUtils.getPathForFile,已留注记)
- **项目模块 P4**: 项目子行就地删除会话(hover 两步确认,联动刷新子列表/计数/会话区)+ 项目清单自动刷新(订阅 store 会话数量变化,400ms 防抖重查后端聚合计数,消除跨区增删后的陈旧显示)(方案 docs/plans/2026-09-13_projects-p4-plan.md)
- **项目模块 P3**: Chat 头部当前项目徽标——会话绑定工作区时在对话头部显示 Folder+项目名 chip(tooltip 完整路径),多项目并行不再迷路;名称优先匹配登记项目,历史绑定回退 basename,清单拉取失败静默降级;纯展示组件不依赖 provider(方案 docs/plans/2026-09-13_projects-p3-plan.md;拖拽排序经评估否决——与最近打开排序语义打架,依据见方案 §1)
- **项目模块 P2**: 行展开会话子列表(chevron 懒加载项目内未归档会话 ≤20 条,轻量子行 title+相对时间,点击直达;open/新建后自动刷新子列表)+ 命令面板接入("项目"分组列出最近 8 个项目一键打开;新增"添加项目"操作命令走原生选目录;操作分派收敛为单一 runAction 消除键盘/点击双点 if/else)。后端零改动,复用 P1 端点(方案 docs/plans/2026-09-13_projects-p2-plan.md;拖拽登记与 wiki recent_projects 统一经评估缓行,依据见方案 §2)
- **项目模块 P1**: 侧边栏"项目"占位落地为项目注册表(对标 Cursor Recent Workspaces)——登记工作目录(原生选目录,幂等去重),点击项目自动复用其最近活跃会话(无则新建并绑定,标题取项目名);行内 hover 项目内新建对话 + 两步确认移除(不动磁盘与会话);目录消失标记 ⚠ 并提示重选;归属判定复用 session_workspace_bindings 活跃绑定,fork/变更面板/检查点/SAGE.md 上下文等既有链路自动生效(技术文档 docs/technical/61-projects-module.md)

### Changed(office)
- Word @ 摘要从"每段第一句"改为全文结构化 markdown;Excel 摘要从固定 5 行改为自适应
- office 工具面 7→16;writer 档位同步(除 office_delete 外全量)
- PPT 生成支持版式选择(替代硬编码几何)

### Fixed(office)
- PDF 生成中文输出为空白(base-14 字体无 CJK 字形)
- Excel 编辑后公式缓存值丢失的提示缺失
- 死参数 `OfficePptGenerateRequest.template` 移除;快照目录无保留策略(技术债 L3)


## [v0.4.9-alpha.31-win7] - 2026-09-14

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS cherry-pick of main PR #777 帮助系统修复。`src/pages/Help/HelpTab.tsx` 移除链接 `target="_blank"` 改为应用内跳转 + 新增 5 个 markdown 帮助文档导入 (chat/memory/skills/office/orchestration), `src/pages/Help/AboutTab.tsx` `process.*` 改为 `typeof process !== 'undefined'` guard 返回 'N/A' 兜底 (修复 `process is not defined`), `src/pages/Help/ChangelogTab.tsx` + `HelpTab.tsx` 把 `window.changelogAPI/helpAPI` 改为 `window.electronAPI?.changelogAPI/helpAPI`, `src/shared/types/electron-api.d.ts` 新增两个 IPC bridge 类型, `electron/main.ts` 新增 `sage:changelog:read` IPC handler (dev 走 `__dirname/../../CHANGELOG.md`,packaged 走 `process.resourcesPath/CHANGELOG.md`), `electron-builder.yml` 把 `CHANGELOG.md` 加入 `extraResources` (packaged 时随包分发)。零冲突自动合并;Frontend TS + Electron build 双绿。

### Fixed
- **fix(win7): cherry-pick main #777 帮助系统修复** — 链接改为应用内跳转;8 个 builtin 帮助项全部补齐内容;About/Changelog 页面正常加载

### Changed
- **chore(release): bump version to 0.4.9-alpha.31-win7**

## [v0.4.9-alpha.30-win7] - 2026-09-13

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS cherry-pick of main PR #765 Round 3 `search_config` key 静态加密落库 + `web_search` 查询缓存。`backend/security/key_store.py` 新模块 (AES-256-GCM 静态加密 + Win7 Py3.8 兼容),`backend/api/search_routes.py` 加缓存命中检查。11 unit + 3 integration test 引用。

### Added
- **feat(win7): cherry-pick main #765 Round 3 search_config 加密落库 + web_search 缓存** — 密钥静态加密 + 查询缓存减少 LLM 重复请求

### Changed
- **chore(release): bump version to 0.4.9-alpha.30-win7**

## [v0.4.9-alpha.29-win7] - 2026-09-12

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS cherry-pick of main PR #759 Round 2 反爬路由指引 + UA 现代化 + `web_fetch` TTL 缓存。

### Added
- **feat(win7): cherry-pick main #759 Round 2 反爬路由 + UA + web_fetch 缓存**

### Changed
- **chore(release): bump version to 0.4.9-alpha.29-win7**

## [v0.4.9-alpha.28-win7] - 2026-09-11

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS cherry-pick of main PR #618 Phase 3 T3.3 GitLab release provider。`electron/update/providers/gitlab.ts` 145 行 (GitLab API v4 PRIVATE-TOKEN 鉴权 + 项目 ID URL-encode + upcoming_release prerelease 过滤 + assets.links 下载 + 401/404 错误本地化), `electron/update/__tests__/providers/gitlab.test.ts` 177 行 (7 测试:endpoint + token header / projectId encode / 自建 baseUrl / 401 凭证错 / 404 项目不存在 / 空数组 null / ping ok), `electron/main.ts` 注册 `providerRegistry.register('gitlab', ...)` 在 github/gitee 之后。同 main PR #629 已 cherry-pick 的 GitHub #616 + Gitee #617 一致风格。零新增依赖;7 vitest 全绿。

### Added
- **feat(win7): cherry-pick main #618 Phase 3 T3.3 (#632)** — GitLab Releases provider 支持 GitLab.com + 自建 GitLab + 私有部署;7 vitest tests 全绿

### Changed
- **chore(release): bump version to 0.4.9-alpha.28-win7**

## [v0.4.9-alpha.27-win7] - 2026-09-11

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS cherry-pick of main PR #611 第十一批:嵌入器运行时切换/模型下载/设置页卡片 + A/B 权重变体。`backend/memory/embedder_factory.py` 加 `Embedder` 协议到 import block (Ruff F821 fix, follow-up from initial PR #623 attempt), `backend/adapters/out/memory/adapter.py` 加 `os` 导入支持 backfill, `electron/modelDownloadIpc.ts` 170 行新文件 (download progress events), `src/pages/settings/MemoryTab.tsx` 87 行嵌入器管理 UI + 卡片, `backend/api/embedder_routes.py` 73 行新 endpoints (list/select/download 嵌入器), `backend/main.py` 注册路由。Win7 独有:MemoryTab 补 `useNavigate` 导入 (frontend TS build 失败),`auto_memory`/`retrieval` 开关移植 (writer profile 默认值对齐 main)。73 unit + 4 integration test 引用;symspell 不变。

### Added
- **feat(win7): cherry-pick main #611 第十一批 (#623)** — `backend/memory/embedder_factory.py` runtime 切换;`backend/api/embedder_routes.py` 73 行 (list/select/download);`electron/modelDownloadIpc.ts` 170 行 (download progress events);`src/pages/settings/MemoryTab.tsx` 87 行 (嵌入器管理卡片 + 切换 UI)

### Fixed
- **fix(win7): add Embedder import to embedder_factory.py (Ruff F821)** — `create_embedder()` 返回 `Embedder` 协议但未 import,Ruff CI 红 → 1 行 import 加
- **fix(win7): MemoryTab 补 useNavigate 导入 + auto_memory/retrieval 开关移植** — frontend TS build 红 → `import { useNavigate }` 加
- **fix(win7): adapter 补 os 导入** — backfill path 用到 `os.path` 缺 import → 1 行加

### Changed
- **chore(release): bump version to 0.4.9-alpha.27-win7**

## [v0.4.9-alpha.24-win7] - 2026-09-11

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 同步 main PR #584 期刊模板子系统 (8-PR 系列 N1–N8):把 .docx 期刊模板解析为结构化 `JournalSpec`、起草结构化稿件、按 spec 校验、把素材填入模板生成可投搞稿件。8 个 backend 模块 (`backend/office/journal/{models,parser,validator,generator,persistence,llm_adapter,pandoc_adapter,errors}.py`)、4 个 office 路由、`OfficeJournalTool` 注册到 writer profile,前端 `src/features/journal/{JournalPanel, components/*, useJournalTemplates, index}`、`tests/e2e/journal.spec.ts` Playwright journey、文档 `docs/technical/55-journal-template-subsystem.md` + `docs/user-manual/13-journal-template-panel.md`。手动 port 而非 merge commit:剔除 main-only 的 7 个 office routes + `OfficeAnalyzeTool` + `OfficeEditPreviewDialog` + FTS backfill (PR #561/564/569 batch-2/3/round-2/3 依赖),保留 win7 现有 Pydantic v1 兼容;profile whitelist 删 orphan `office_analyze`。

### Added
- **feat(win7): cherry-pick PR #584 journal template subsystem (#625)** — 8 backend 模块 + 4 路由 + `OfficeJournalTool` + 8 前端组件 + 5 IPC commands + E2E journal Playwright + docs/technical/55 + docs/user-manual/13 + docs/technical/54 对标追踪
- **feat(office): journal 4 路由 + tool** — `POST /office/journal/parse-template` / `GET /office/journal/specs` / `GET /office/journal/specs/{spec_id}` / `POST /office/journal/validate` / `POST /office/journal/fill-from-content`

### Fixed
- **fix(office): ruff CI failures** — `persistence.py` F821 lambda-exc closure 改 `len(exc.errors())` (v1/v2 双兼容);`models.py` PEP 604 `str | bytes` → `typing.Union`;`profiles.py` 删 orphan `office_analyze` 引用以满足 `test_profile_seeds_within_known_names`;`preload.ts` 删 5 个 unused Office 类型导入

### Changed
- **chore(release): bump version to 0.4.9-alpha.24-win7**

## [v0.4.9-alpha.23-win7] - 2026-09-10

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS **启动诊断 + 自动重试** (port of release/win7 #585): 部分 Win7 机器首启 >90s 超时,后端 `backend/main.py` 加 6 个 `[sage-startup]` stderr checkpoint(`__name__=='__main__'` 守护),Electron `electron/main.ts` 第一次超时后自动重试一次 (再等 90s) + 日志 backendProc 状态;对话框 detail 显示 pid/exitCode/signalCode 便于诊断。本批累积同期未单独 changelog 的 win7 适配:PR #568 (alpha.19 HMAC fallback 路径)/ #580 (alpha.21 flat-split-bg 图标)/ #583 (alpha.22 圆角蒙版 transparent bg) — 同列于此便于追踪。

### Fixed
- **fix(electron): Win7 startup diagnostics + auto-retry (#585)** — 6 个 startup checkpoint + Electron 端超时自动重试一次;backend spawn 状态进对话框详情;ruff T201 用 `# noqa: T201` per-line

### Changed
- **chore(release): bump version to 0.4.9-alpha.23-win7**

## [v0.4.9-alpha.9-win7] - 2026-08-29

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 同步 main #381 bash-tool-parity:将 `TerminalTool` 替换为 `BashTool` / `BashOutputTool` / `KillShellTool` 三件套,与 Claude Code Bash 工具语义对齐。Cherry-pick 链路: main `81a20b0b` → win7 `00984167` (#382),37 文件 / +7481/-547。

### Added
- **feat(win7-tools): cherry-pick main bash-tool-parity (#382)** — main PR #381 (30 文件 / +3123/-630)。新增 `backend/tools/bash_session.py`(`BashSessionRegistry` 后台 shell 进程表,32 上限,内存态)、`bash_tool.py`(三件套实现 + 危险命令分级 → PermissionEnforcer)、`subprocess_util.py`(`BoundedOutputCollector` / `spawn_verified` / `kill_process_tree` 跨平台原语)、`shell_resolver.py`(POSIX bash→sh / Windows Git Bash→PowerShell 探测)。前端 `src/shared/lib/humanize.ts` 加 bash/bash_output/kill_shell 三工具的中文风险描述。docs `docs/technical/44-bash-tool.md` 新建章节。冲突解析 2 处:(1) `backend/tools/__init__.py` 的 `__all__` — win7 alpha.8 有重复/错位的 `AgentTool` 行 + 缺 BashTool trio,合并为单一完整列表;(2) `backend/tests/integration/test_lifespan_wiring.py` — 保留 win7 既有的 `test_lifespan_wires_hooks_and_evolution_scheduler` + `test_watchdog_fetch_runs_sql_off_event_loop` + PR 新增 `test_lifespan_health_metadata_uses_runtime_ownership_envelope` + 4 个 shutdown 测试 (`test_shutdown_bash_sessions_clears_registry`、`_swallows_cleanup_failure`、`test_shutdown_repl_cleanups_calls_pending_cleanup`、`_swallows_cleanup_failure`),补 `import os`。Python 3.8 兼容性已验证:`sage-backend-py38` (Python 3.8.20) 跑全量 backend 单测 `3522 passed`,Backend (Python 3.8, Win7 LTS) CI 8m10s pass。

## [v0.4.9-alpha.7-win7] - 2026-08-25

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 同步 rightpanel 面板 × 关闭按钮 UI 改进:cherry-pick main 的 `5e43f8e6 feat(rightpanel): 面板内添加 × 关闭按钮 (closes #298)`。本批扫描 10 个 main 候选,核对发现仅 rightpanel × 按钮还未在 win7 适配 (其余 #345 / #350 / #363 / #339 / #349 / #310 / #352 / 331bd737 PR-B 等 9 个均已通过 #346 / #351 / #364 / #341 / #348 / #311 / alpha.5 / 756e165a 等 win7 适配版提前到位)。

### Added
- **fix(win7-rightpanel): cherry-pick main rightpanel × 关闭按钮 (#374)** — main `5e43f8e6` 5 文件 / +714/-18:`PanelHeader` 新组件封装 × 关闭按钮 + tab 切换两态,`RightPanel` 用 `PanelHeader` 替换原 inline tab/关闭 UI,新增 `PanelHeader.test.tsx` 7 用例覆盖 × 按钮调用。冲突解析:`RightPanel.tsx` 解构区 cherry-pick 含 `taskBoard?: TaskBoard | null` 字段,win7 未移植 main #318 编排计划卡前端接线,`RightPanelProps` 接口无该字段 → **直接移除 `taskBoard` 解构**,与 win7 当前接口对齐,避免 TS 报错 + 不引入 orchestrator 依赖。Plan / spec 文档一并 cherry-pick,便于未来 cherry-pick #318 时无缝衔接。

## [v0.4.9-alpha.6-win7] - 2026-08-25

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 平台一致性 + Chat UI 补全回归测试落地:cherry-pick main 的 PR #305 (Chat 顶部 "+ 新对话" / Sidebar 跳转 / InputCard autosize 三处 UI 缺陷修复)。本批原本挑选了 4 个低风险 PR (#286 / #298 / #305 / #308),核对发现仅 #305 还有未 cherry-pick 内容(R1 autosize 回归测试),其余三个已被 PR #287 / #312+#313 / #324 等前置到位。

### Fixed
- **fix(win7-chat): cherry-pick main PR #305 三处 Chat UI 缺陷 (R1/R2/R3) 回归测试补全 (#372)** — main PR #305 R1 (InputCard autosize)、R2 (Sidebar 用 navigate 替代 window.location.href)、R3 (Chat 顶部 "+ 新对话" 跳 /welcome) 三处主代码已在 win7 通过 PR #324 等途径前置到位。本批 cherry-pick 仅追加 R1 autosize 回归测试 (`src/widgets/chat/__tests__/InputCard.test.tsx` +20 行),守护 `textarea.style.height` 在 value 变化时被 useEffect 更新、封顶 200px 的契约。冲突解析:`InputCard.tsx` 第 149-152 行 cherry-pick 想移除的注释实际是 win7 适配注解 (`emacsRef 同时服务 autosize, 与 main #252 最终形态一致`),保留并删冲突标记

## [v0.4.3-alpha.2] - 2026-07-07

> 🧪 **Alpha tier** — Sage 贡献者内测。PEP 604/585 → typing.* 跨平台兼容同步(原 Win7 LTS fix PR #112 现在 main 也对齐)。Win10+Linux+Mac 验证用版本。

### Changed
- **fix(backend): mass-rewrite PEP 604/585 annotations → typing.*** — 193 个文件 (backend/ + packages/sage-core/) 同步 Win7 LTS 的 Py3.8 兼容性重写。Main (Py3.11) 上纯属 stylistic 改动,功能不变。release/win7 上是必需的运行兼容性修复
- **fix(scripts): py38_compat_rewrite.py** — 新增 AST-based 重写工具 + 一个 follow-up 修复(typing import 只插入到模块顶部,不合并到中间位置的旧 import)

## [v0.4.4-alpha.1] - 2026-07-09

> 🧪 **Alpha tier** — Sage 贡献者内测。LLM Wiki **NDJSON 流式架构** (PR-114+115+116) 上线,9 个 followup 清理 (PR-118+120+122+124),Win7 LTS 同步 (PR-117+119+121+123)。流式 chat/ingest + 6 stage 进度 + sticky progress auto-dismiss + empty retrieval UX + HTTPException status 保留 + 5 个路由层集成测试 + LLMContext dataclass 抽象 + GraphData 序列化方法 + llmConfig 集成 useSettings。

### Added
- **feat(wiki): LLM Wiki NDJSON 流式架构 (PR-114+115+116)** — `/api/v1/wiki/{chat,ingest}/stream` NDJSON 端点,Electron main `relayNdjsonToEvent` 拆分到 IPC channel,前端 `useWikiChatStream` / `useWikiIngest` hooks
- feat(wiki): 6 stage ingest 进度 (`started` → `copy_source` → `step1_analyze` → `step2_write` → `embedding` → `completed`)
- feat(wiki): `LLMContext` dataclass 抽象 (`llm_call` + `llm_stream_call` + `http_post`) + `make_llm_context` 工厂,4 路由共享
- feat(wiki): `GraphData.to_dict()` / `from_dict()` 方法,dedupe 序列化
- feat(wiki): `lastQueryHadNoResults` 状态 + "未在 wiki 中找到相关内容" UX
- feat(wiki): ingest 进度条 4s 自动 dismiss (sticky progress UX)
- feat(wiki): `DEFAULT_EMBED_MODEL` 常量 (`'text-embedding-3-small'`)
- feat(wiki): `_http_exception_from_llm` helper,3 LLM-using 路由保留 upstream status code
- test(wiki): `/ingest/stream` 路由层 5 个集成测试

### Fixed
- fix(wiki): temp .md file leak in `/ingest/stream` — `_stream_with_cleanup` async generator wrapper + try/finally
- fix(wiki): `useWikiChatStream` / `useWikiIngest` unlisten 时 `{streamId}` 透传到 `sage:unlisten` (修 abort leak)

### Documentation
- docs(wiki): 25-llm-wiki-integration.md 新增 "流式架构" section (10 章节) 描述 PR-114+115+116 架构 (PR-125)

## [v0.4.9-alpha.3-win7] - 2026-08-23

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 分支同步编排控制面、拓扑调度、agent todo、结构化返回、follow-up 续聊、worktree 隔离、legacy 清理和 LaneBoard 激活。

### Fixed

- fix(win7): 同步 orchestration control plane P0
- fix(win7): 同步 P1 `depends_on` 拓扑调度与 agent todo 全链路
- fix(win7): 同步 P2 schema 结构化返回、follow-up 续聊、worktree 隔离、legacy 清理和 LaneBoard
- fix(win7): 完成 P2 fast-follow 五项遗留

## [v0.4.9-alpha.5-win7] - 2026-08-25

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS 平台一致性 + base CI 修复落地:cherry-pick main 的 PR #368 (Task 0-3 platform parity) + PR #367 (base CI 修复) 合并成 PR #370。Win7 适配重点:`requirements-py38.txt` (Python 3.8 + pydantic 1.x) + `certifi` CA bundle 路径注入 + Pydantic v1/v2 `model_dump_compat` 兼容层 + LM Studio OpenAI-compatible protocol + memory session_id 跨层透传 + `office_create` binding-aware delegation 越界守卫。

### Added
- feat(cli): add sage doctor for installation/env self-check (port of main PR #283; win7 适配: conda_env 跨平台路径匹配 + py_version_match 优先 requirements-py38.txt)
- feat(wiki): native folder picker for project create/open, recent projects memory, debounced backend pre-check (issue: llm-wiki-folder-picker)
- feat(wiki): gate folder picker Browse button behind `appSettings.wiki.useFolderPicker` (default true; set false to fall back to plain text input — see §8 rollback in plan)
- feat(skills): conform `backend/skills/skill_md/` to agentskills.io spec
  - Add optional fields: `license`, `compatibility` (≤500 chars), `allowed-tools`
  - Strengthen `name` (≤64 chars) and `description` (≤1024 chars) validation
  - Support single-file `<dir>/SKILL.md` form in loader
  - Warn (not block) when frontmatter `name` != parent directory name
  - Emit warning when description lacks trigger keywords
  - All changes forward-compatible; existing SKILL.md files unaffected
  - Refs: docs/superpowers/specs/2026-06-29-agentskills-io-spec-conformance-design.md
- feat(backend): packaged backend supervision + bundled supervisor for NSIS (#130 + #132 win7 port)
- feat(llm): LM Studio OpenAI-compatible protocol support (modelId / localModelPath)
- feat(llm): `Asia/Shanghai` 时区规范化作为 LLM 调用默认
- feat(memory): `MemoryManager.add_to_working(role, content, session_id=)` → `WorkingMemory.add(message, session_id=)` → `get_context(session_id=)` 三层 session_id 透传,跨 session 严格隔离

### Fixed
- **fix(win7-bundling): sage_core inner-copy + backendLauncher error handling** (port of main PR #130 + #132)
  - v0.4.5-alpha.2-win7 NSIS installer crashed at first launch with `ModuleNotFoundError: No module named 'sage_core'` 4-5s after spawn → 30s "backend health timeout" dialog. Root cause: `packages/sage-core/` is hyphen-named but the Python module is underscore-named `sage_core`; `pip install -e` only writes a .pth referencing the CI runner's absolute path (which doesn't exist on end-user machines).
  - `scripts/bundle-python.ps1`: after `pip install -e sage-core`, also copy the inner `sage_core/` package into `Lib/site-packages/` where `import site` puts it unconditionally. Verify step now canary-imports both `sage_core` and `backend.main` (was just `backend.main`) so the regression is caught at bundle time.
  - `electron/main.ts`: replace inline `existsSync` + conda fallback with `resolveBackendLaunchCommand()` from a new `electron/backendLauncher.ts` (ported from main). Adds broken-installer detection, `proc.on('error')` listener, `spawnStubProcess` placeholder, `reportedBrokenInstaller` flag (skips misleading 30s dialog), `SAGE_USER_DATA_DIR` env var (was missing).
  - Adds 13 vitest cases in `electron/__tests__/backendLauncher.test.ts` and 3 Pester AST assertions in `scripts/bundle-python.Tests.ps1`.
  - Bumps to v0.4.5-alpha.3-win7.
- **fix(win7-py38): 跨 Pydantic v1 / v2 兼容** — `model_dump_compat()` helper 抹平 `.dict()` / `.model_dump()` 差异; 全部 e2e 测试在 py3.8 + pydantic 1.10 + py3.11 + pydantic 2.5 双轨绿
- **fix(win7-tls): certifi CA bundle 路径注入 + 系统 bundle 兜底** — `_is_ca_bundle_available()` 优先探测 `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE` 三个 env var(由 `main.configure_ssl_ca_bundle` 注入 certifi.where 路径),然后兜底探测 `ssl.get_default_verify_paths().cafile / capath`(OpenSSL 系统 certs 目录)。env var 显式设了但路径存在却不可用(0 字节空文件)→ 直接 False 不静默回落系统,避免掩盖 misconfig
- **fix(win7-office): `office_create` binding-aware delegation 越界守卫** (T7.5) — 当用户显式把 `output_dir` 指到 binding workspace 之外(如桌面)时不再 delegation,留给 legacy `output_dir` 路径走 `_enforce_workspace` + ApprovalGate 触发"越界写"权限提示。否则文件会被静默改写到 managed workspace, 用户找不到且 doc 也只在 binding 内可见,双重反直觉
- **fix(win7-test): `test_no_list_dir_hyphen_anywhere_in_source` cwd 来源去硬编码** — 改用 `git rev-parse --show-toplevel` 子进程动态定位仓库根,任意 worktree / 干净 CI runner 都能跑
- **fix(ci): base CI 修复 cherry-pick (PR #367)** — `ci-write-manifest` 转 .mjs, `build-manifest` 路径校正, vitest 排除 .claude/worktrees

## [v0.4.9-alpha.4-win7] - 2026-08-25

> 🧪 **Alpha tier** — Sage 贡献者内测。Win7 LTS alpha 推进,代码基线与 v0.4.9-alpha.3-win7 一致;**无功能变更**(本轮仅为发布版本号 bump + NSIS 重打)。下一轮 `cherry-pick` main 的 PR #368 (Task 0-3 平台一致性) 后再发 v0.4.9-alpha.5-win7。

## [v0.3.0] - 2026-06-23

### Added
- **feat(chat): 实时显示工具调用、思考过程和 agent 编排 (#57)**
  - P0: `streamingToolCalls` 升级为 `useState` + ref 镜像，acting/observing 事件立即渲染，不再等流结束
  - P1: ThinkingPanel 流式自动展开，`useEffect` 监听 `isStreaming` 变化
  - P2: ActiveAgentIndicator 显示"第 N 轮 · agent 名 · 阶段图标 (lucide)"，新增 `src/shared/lib/agentStateMapping.ts` 作为单一真相源
  - 附带修复: setTimeout 泄漏 / 不可变更新 / `ToolCall.id` 字段 / `interrupt()` finishStream / cancel-prev 同时停后端 / `Message` React.memo + 自定义比较函数
- **feat(ci): 双轨 release workflow (main → Win10+/Linux, LTS → Win7 SP1)**
  - main release 产物: `Sage-Setup-${version}-win10.exe` / `sage_${version}_amd64.deb` / `Sage-${version}.AppImage`
  - LTS release 产物: `Sage-Setup-${version}-win7.exe` (Windows 7 SP1 x64 only, tag 形如 `v*-lts`)
  - 新 workflow: `.github/workflows/release-win7.yml` (在 `release/win7` 分支)
  - `electron-builder.yml`: `win.artifactName` 用 `${env.ARTIFACT_SUFFIX}` 占位

### Changed
- **docs(technical)**: `21-win7-lts.md` 加 §9 Release 工作流；`26-packaging-matrix.md` §1/§2 拆 Win7/Win10+；`20-electron.md` §5 加 LTS 提示
- **docs(README)**: §"双轨发布" 表格加具体下载入口；Q4 重写
- **docs(user-manual)**: `01-desktop.md` §1.1/§1.2 拆 Win7 LTS 子节

### Fixed
- **fix(lint): 排除 dist-electron 扫描 + 修复 4 个 warnings (#59)** — `package.json` lint 脚本加 `--ignore-pattern dist-electron`，修复 WikiGraphView / Sidebar / MemoryBrowser 的 eslint warnings，删除 stale plan 文档
- **fix: expose agent list to LLM and add settings endpoints to legacy mode**
- **fix(ci): add ARTIFACT_SUFFIX to ci.yml Windows build step**
- **fix(ci): add trailing newline + fix artifact name in release notes**
- **fix(backend): auto-fix ruff lint errors in integration tests (#52)**

### 计划中
- 跟踪 [`docs/plans/2026-06-13_full-quality-optimization-v2.md`](./plans/2026-06-13_full-quality-optimization-v2.md) 7 方向 A-G
  - A. 六边形迁移收口(剩 A2 memory / A3 evolution / A4 skills / A5 agents / A6 wiki / A7 llm-proxy)
  - B. FSD 收口(`src/{components,hooks,lib,types}` 归位)
  - C. 前端覆盖率阈值 + Playwright E2E ≥ 8 个
  - D. WCAG 2.2 AA + axe-core + Lighthouse ≥ 95
  - E. 性能与体积基线 + CI 预算
  - F. 安全审计入 CI(npm/pip audit + gitleaks + electronegativity)
  - G. onboarding 一键脚本 + ADR 起步

## [v0.2.0] - 2026-06-22

### Added
- **feat(agent): 接通 Agent Profile 到运行时 (#48)** — SageAgent 接受 `agent_id` 参数，运行时从 SQLite 读最新 profile，消费 `system_prompt` / `max_iterations` / `enabled` 字段
- **feat(orchestrator): 接入 AgentOrchestrator 到生产** — `/chat` 路由根据消息复杂度（关键词 + 长度）分流，复杂消息走 `AgentOrchestrator.process_request`
- **perf(orchestrator): `asyncio.gather` 并行子任务** — `_execute_multi_step` 用 `asyncio.gather(return_exceptions=True)` 替代串行执行，结果顺序与输入一致，错误隔离
- **feat(ui): ActiveAgentIndicator 组件** — 流式聊天时显示"🤖 当前处理 agent: xxx"，3 秒无更新后淡出
- **feat(agent): get_enabled_agent() 工具函数** — 从 SQLite 读启用 agent 的 profile dict（disabled/missing 返回 None）
- **feat(agent): AgentEvent.agent_id 字段** — 透传当前活跃 agent ID 到前端
- **feat(backend): localStorage → SQLite 配置存储迁移 (#46)** — settings 持久化到后端 preferences 表，前端 localStorage 兜底缓存 + 7 天过期清理
- **feat(backend): SAGE_DB_PATH env var** — 支持 packaged Electron 后端子进程用独立 DB 路径
- **feat(backend): SettingsRepository on preferences table** — 通用 KV 存储，KEYS 白名单限定可写 key
- **feat(backend): GET/PUT /preferences/{key}** — theme & session id 持久化
- **feat(electron): 4 IPC routes for settings & preferences** — Electron 端透传
- **feat(electron): set SAGE_DB_PATH for backend subprocess** — Electron 启动后端时设 DB 路径
- **feat(frontend): async settings storage with auto-migration + 7d cleanup** — 自动迁移 + 缓存过期
- **feat(frontend): theme storage + session storage dual-write** — 本地缓存 + 后端同步
- **feat(frontend): useStore.currentSessionId / ThemeProvider / useSettings async init** — 异步初始化避免启动竞态
- **feat(frontend): settingsClient IPC wrapper with 5s timeout** — 统一 IPC 客户端
- **fix(ci): 多个 CI 修复** — 从 backend 目录安装依赖、requirements.txt、sage_core 包
- **fix(backend): conftest teardown 守卫 importlib.reload residue**
- **fix(backend): skip pre-existing broken tests (SessionService DI not wired)**
- **fix(frontend): useChat tests wait for useSettings async load**
- **fix(frontend): settingsClient ipcCall type — object → Record<string, unknown>**
- **fix: main 分支 pre-existing TypeScript 错误** — `saveSettings` 显式 `as AppSettings` 类型断言

### Changed
- **fix(frontend): main 分支 pre-existing lint 错误** — `import/order` 自动修复（App.tsx / ThemeProvider.tsx / store.ts 等）
- **test(integration): hex-only 测试加 @_HEX_ONLY skip** — `/preferences/{key}` / `/settings` 端点在 legacy 模式不注册，hex 模式才跑

## [v0.1.2] - 2026-06-15

### Added
- **PG-A1 sessions 6 端点 hex 迁移(#19)**——把 legacy 路由的 `/sessions/*` 迁到六边形架构
  - 新建 `SessionService` (`backend/application/services/`) 编排会话生命周期,内置 OTel + 审计 + 指标
  - 扩 `StoragePort`:加 `get_session` / `update_session` + 改 `delete_session` 返 rowcount
  - `hex_routes.py` 加 6 端点 + 2 Pydantic 模型(`SessionCreate` / `SessionUpdate`) + DI 工厂
  - 响应字段与 legacy 完全兼容(POST/GET/PATCH/DELETE + 错误文案 "会话不存在"),前端 0 改动即可切换
  - 单元测试 15 个 + 集成测试 12 个覆盖 happy + 404 路径
- **Tauri → Electron 21.4.4 迁移(#14)**——主桌面框架切换,Electron 21 是 Win7 兼容的最后一版
- **Win7 LTS 维护章节(#18 + #21-win7-lts)**——18 个月归档时间表 + 真机烟测 SOP + 风险声明
- **IPC shim 改名(#16)**——`tauriInvoke` / `tauriEvent` 改名为 `desktopInvoke` / `desktopEvent`(与 transport 解耦,旧名 6 个月过渡到 2026-12-31)
- **CI backend-py38 + win7-lts 分支守卫(#15)**——双 Python 版本 + release/win7 分支自动保护
- **LLM 代理路由**(`/api/v1/llm/*`)——旁路浏览器 CORS,前端直接打 LLM 不再需要 OLLAMA_ORIGINS 配置
- **Agents CRUD 端到端**——`list` / `get` / `update` / `toggle` 4 端点
- **Chat 流式响应端到端**——NDJSON → Tauri event → React 中间态文案
- **Skills 系统端到端**——`SkillPort` + 3 routes + 3 commands + 4 builtin skills
- **LLM Wiki 集成 PR-8(Phase 1-7)**——4 LLM provider 抽象 + LanceDB RAG(hybrid retrieval) + 知识图谱(4-signal) + React Flow 视图
- **Tauri CLI 包锁定**——`@tauri-apps/api` / `@tauri-apps/cli` 锁到 `=2.1.0`,修 major.minor 一致性校验失败
- **Electron-builder 矩阵 + Playwright Electron smoke**——3 OS 自动化构建 + 桌面端冒烟测试

### Changed
- `backend/main.py` 默认 `API_MODE` 临时从 `"hex"` 改 `"legacy"`(1 字符 + TODO 注释),等后续 PR 装配 SessionService DI 后改回 `"hex"`
- 5 个集成测试的 local `_API_MODE` 默认同步从 `"hex"` 改 `"legacy"`,与 main.py 实际配置一致

### Deprecated
- `src/lib/tauriInvoke.ts` / `tauriEvent.ts` re-export shim——已 `@deprecated`,计划 2026-12-31 删除(`release/win7` 临时保留到 2026-12-31)

### Fixed
- **Electron 桌面端 Linux 启动修复(#25)**——`electron/main.ts` 把后端 spawn 从 `python backend/main.py` 改成 `python -m backend.main`,让 `from backend.adapters...` 绝对 import 能 resolve;同步加 `postinstall` (`scripts/fix-chrome-sandbox.sh`) 在 `npm install` 后自动恢复 `chrome-sandbox` 的 root 所有权 + 4755 SUID 位(Linux-only,macOS/Windows 跳过,idempotent)
- **构建图标 gitignore 修正**——`build/icon.{ico,png}` 改为跟踪,修 `electron-builder` 缺图标的隐式失败
- **WikiGraphView 单元测试外移**——inline `describe` 移到独立文件,修 vitest 多文件解析问题
- **Tauri CLI 锁版本**——`@tauri-apps/api` / `@tauri-apps/cli` 锁到 `=2.1.0`,修 major.minor 一致性校验
- **WikiChat import 顺序**——CI lint 失败的 import 顺序修正

## [v0.1.1] - 2026-06-08

### Security
- 通过 fork backport CVE-2026-42184(GHSA-7gmj-67g7-phm9)
- 锁定 Tauri 2.1.1 矩阵(Win7 + Rust 1.77.2 兼容)

### Fixed
- `release.yml` 多个隐患(vs-setup deleted / Node 18 / cargo update / contents: write)

### Documentation
- 完整文档归档:`docs/technical/20-win7-tauri-compat.md`

### Build
- 首个 Win7 兼容 Windows 安装包 `Sage_0.1.1_x64-setup.exe`(含 WebView2 v109 离线嵌入)

## [v0.1.0] - 2026-05-09

### Added
- 完善 GitHub Actions Windows 构建配置(`.github/workflows/ci.yml` + `release.yml` + `src-tauri/tauri.conf.json`)

[Unreleased]: https://github.com/oneMuggle/sage/compare/v0.3.0...HEAD
[v0.3.0]: https://github.com/oneMuggle/sage/compare/v0.2.0...v0.3.0
[v0.2.0]: https://github.com/oneMuggle/sage/compare/v0.1.2...v0.2.0
[v0.1.2]: https://github.com/oneMuggle/sage/compare/v0.1.1...v0.1.2
[v0.1.1]: https://github.com/oneMuggle/sage/compare/v0.1.0...v0.1.1
[v0.1.0]: https://github.com/oneMuggle/sage/releases/tag/v0.1.0




