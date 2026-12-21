# 选题模式参考库（lean 版 15 pattern）

> 源自 ResearchStudio IdeaSpark 对 1,947 篇 ICLR/ICML/NeurIPS（2021–2025）论文归纳的
> ideation pattern taxonomy，此处精选 15 条 lean 版，供选题对话**候选生成**时参考。
> **仅作启发**：anti-patterns 只用于**审计**阶段（生成端读了会先验污染）。
> 每条给出 Definition（是什么）/ Operational signature（怎么认出来）/ When to apply（何时用）。

1. **assumption_audit_and_pivot（假设审计与转向）**
   - Definition：审视领域内被默认的前提假设，找到失效边界并把「假设不成立处」作为贡献来源。
   - Operational signature：论文以「既有方法都假定 X，但 X 在场景 S 不成立」开场并给出修复。
   - When to apply：领域规范长期未变、某假设明显随规模/分布漂移时。

2. **architectural_operator_substitution（架构算子替换）**
   - Definition：把模型中的某个算子/模块换成数学性质更好的替代（如 attention → 状态空间 / 卷积 → 傅里叶）。
   - Operational signature：核心贡献是一个可替换单元，理论或实验给出替代的复杂度/泛化优势。
   - When to apply：瓶颈明确落在某个模块的计算或表达能力上时。

3. **generative_process_redesign（生成过程重设计）**
   - Definition：重写数据的生成/采样/训练轨迹（扩散步、课程、蒸馏路径），而非只改损失或结构。
   - Operational signature：贡献围绕「过程」展开（轨迹、步数、噪声调度、采样器）。
   - When to apply：生成模型质量受过程设计限制而结构改动收益饱和时。

4. **controlled_diagnostic_design（受控诊断设计）**
   - Definition：用精心设计的对照与消融分离混杂变量，回答「到底因为什么有效」。
   - Operational signature：主表不是刷 SOTA，而是受控对比 + 机制归因；负对照必不可少。
   - When to apply：现象已有但归因不清；**测量型贡献不能当方法锚点的搭档（evaluation-only 应放进 falsification）**。

5. **unify_into_shared_representation（统一共享表示）**
   - Definition：把两个或多个异质任务/模态/阶段统一到同一表示空间，用一个模型/目标解决。
   - Operational signature：输入侧多模态/多任务 → 单一 encoder/decoder，收益来自共享结构。
   - When to apply：多管线重复建设、任务之间存在可共享结构时。

6. **reframe_as_solvable_object（重构为可解对象）**
   - Definition：把原本难解的问题重新表述为已有成熟工具的数学对象（如把检索变图搜索、把对齐变最优传输）。
   - Operational signature：论文第一贡献是「问题现在是 Y 问题」，随后套用 Y 的工具。
   - When to apply：原问题表述让现有工具用不上时。

7. **self_supervised_signal_engineering（自监督信号工程）**
   - Definition：设计新的自监督前置任务或构造伪标签/对比对，让无标注数据产生有用梯度。
   - Operational signature：无需新人工标注；核心是信号构造规则（正负对、伪标签过滤）。
   - When to apply：标注昂贵、但原始数据/交互日志丰富时。

8. **structural_prior_encoding（结构先验编码）**
   - Definition：把领域已知结构（对称性、图、层级、因果方向）显式编码进模型结构或损失。
   - Operational signature：架构里出现对应结构（等变层、树形掩码、偏序约束）。
   - When to apply：领域结构明确但通用模型学习效率低时。

9. **algebraic_equivalence_unification（代数等价统一）**
   - Definition：证明两个看似不同的方法在代数上等价，由此统一并推导更强变体。
   - Operational signature：定理化贡献 + 由统一式导出的新算法。
   - When to apply：文献里同构方法各说各话、符号体系林立时。

10. **heterogeneous_decomposition（异构分解）**
    - Definition：把一个整体任务按异质子能力拆开，分而治之再融合。
    - Operational signature：流水线/专家分工明显，收益来自拆解而非单模块变强。
    - When to apply：单一模型无法兼顾互相冲突的子目标时。**注意：该 pattern 与多种 pattern 的两两组合
      在实证中是 reject 偏向（见下方 anti-patterns），组合使用需给出缓解设计。**

11. **decompose_and_delegate（分解委托）**
    - Definition：把任务分解后委托给不同的工具/子代理/检索源，主控只做编排与整合。
    - Operational signature：系统图里出现 router/planner + 多个 executor。
    - When to apply：单次前向无法覆盖异构子步骤（检索/计算/校验）时。

12. **relax_discrete_search_to_continuous（离散搜索松弛为连续）**
    - Definition：把离散选择/组合搜索松弛为连续可微形式（软选择、Gumbel、连续放松）再优化。
    - Operational signature：方法核心是从离散目标到连续目标的转换 + 回投策略。
    - When to apply：搜索空间离散导致梯度方法不可用时。

13. **adapt_via_conditioning（条件化适配）**
    - Definition：不改主干权重，用条件输入（提示、调制、检索上下文）适配新分布/新任务。
    - Operational signature：参数冻结 + 条件注入；贡献是条件构造与注入位置。
    - When to apply：多任务/多领域共享主干、微调成本不可接受时。

14. **characterize_limit_then_surpass（刻画极限再超越）**
    - Definition：先给出某类方法的能力上界分析（何时必败、界在哪里），再设计突破该界的方法。
    - Operational signature：理论界/不可能性结果 + 越过该界的构造。
    - When to apply：经验改进缺乏原则性解释、社区对该方法的天花板有争论时。

15. **targeted_self_supervised_objective（定向自监督目标）**
    - Definition：针对某个已知失效模式设计定向的辅助目标或正则（不是通用对比学习）。
    - Operational signature：损失函数与失效模式一一对应，消融显示只在该模式上有效。
    - When to apply：失效模式已定位清楚，通用目标无法针对它时。

## Anti-patterns（仅审计阶段使用，勿在候选生成时注入）

- `heterogeneous_decomposition` 与多数 pattern 的 **两两组合**在实证中 reject 偏向：拆解 + 另一个机制
  同时出现时，需要明确「拆解带来的增益不能由另一机制单独解释」的对照设计，否则审计时判为风险组合。
- 生成端不使用本节：先验注入会让候选趋同，anti-pattern 只在 Phase 3 审计（critique）阶段对照检查。
