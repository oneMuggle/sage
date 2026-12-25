# 长会话虚拟化：turn 行虚拟滚动 + live tail（ZCode 模式）

> 2026-12-25 新增（§246 后续路线第 2 项余量「长会话窗口化/虚拟化」）。依赖
> §248 的软件渲染性能档与 §249 的订阅拆分。main / win7 对应 PR 同内容。

## 一、问题与目标

`MessageList` 此前只有「尾窗裁剪」：running 会话渲染最近 60 条，**非 running
会话（completed / failed / undefined）R96 自动展开全部消息**。长会话（数百条）
打开或流结束瞬间会把全部 `Message`（ReactMarkdown / Shiki / 工具卡）一次挂载，
DOM 数量与 React commit 成本随会话长度线性增长；§248 的
`content-visibility: auto`（且仅软件档）只省布局绘制，不省 DOM 挂载与 commit。

目标：长会话改用 `@tanstack/react-virtual`（已在依赖，`VirtualSessionList`
在用）按 **turn 行**虚拟滚动——只挂载视口附近行（overscan 2）并动态测高；
**最后一行（live tail）常驻常规文档流**（ZCode 模式：流式轮不进入绝对定位的
虚拟行，避免测高回填导致轮尾跳动 / 重挂载）。小会话（行数 < 阈值）与未提供
滚动容器（单测）保持原 plain 路径不变。

## 二、模块与接口

### 2.1 `src/widgets/chat/messageListVirtualization.ts`（新建，纯函数/常量）

- 常量：`VIRTUALIZE_MIN_ROWS = 24`（turn 行数阈值）、`ROW_OVERSCAN = 2`、
  `ESTIMATED_ROW_HEIGHT = 160`、`VIRTUAL_SCROLL_END_THRESHOLD_PX = 96`
  （与 `useChatStickyScroll` 的 `BOTTOM_THRESHOLD_PX` 对齐）。
- `shouldVirtualizeMessageList({ rowCount, hasScrollRef })`：
  `hasScrollRef && rowCount >= 24`。
- `splitLiveTailRow(rows)` → `{ virtualRows, liveRow }`：最后一行作 live
  tail，其余进入虚拟列表；输入不可变。
- `findTurnRowIndex(rows, messageId)`：消息 → turn 行下标（standalone 按
  `message.id`，turn 按 `messages` 成员），供 jump 定位虚拟行。
- `computeScrollMargin(spacerEl, scrollEl)`：`spacer.top - scroll.top +
scrollTop`（clamp ≥ 0）——`MessageList` root 的 `p-4` 包边等偏移。

### 2.2 `MessageList.tsx`（虚拟路径 + live tail）

- 新可选 prop `scrollRef?: RefObject<HTMLElement | null>`（Chat 页传入消息
  滚动容器 ref）。
- `virtualize = shouldVirtualizeMessageList({ rowCount:
groupMessagesIntoTurns(messages).length, hasScrollRef: scrollRef != null })`。
- **virtualize 时**：
  - `visible = messages`、`hiddenCount = 0`（不渲染「加载更早」；虚拟滚动
    本身限定挂载行数），`turnItems = groupMessagesIntoTurns(messages)`。
  - `splitLiveTailRow(turnItems)` → `virtualRows`（前 n-1 行）+ `liveRow`（最后一行）。
  - `useVirtualizer({ enabled: virtualize, count: virtualRows.length,
getScrollElement: () => scrollRef?.current ?? null, estimateSize, overscan: 2,
getItemKey (useCallback), scrollMargin, anchorTo: 'end',
scrollEndThreshold: -1 })`。`scrollEndThreshold: -1` 禁用 virtual-core 基于
    「虚拟列表距底距离」的 `wasAtEnd`（该距离不含 live tail，会把在 live tail
    内上滚阅读误判为贴底、行测高时整屏平移）；`anchorTo: 'end'` 只保留「行 key
    变化时锚定视口」。贴底测高补偿由
    `shouldAdjustScrollPositionOnItemSizeChange` 谓词承担：按真实滚动容器
    `scrollHeight - clientHeight - scrollTop`（含 `distance - delta` 校验增长前
    贴底，抵消绝对定位子项已溢入 scrollHeight）返回 true；非贴底时等价库默认
    口径（首测必补偿 + 仅视口上方行 + 回滚方向抑制）。
  - spacer `<div style={{ height: getTotalSize(), position: 'relative' }}>`；
    每个虚拟行绝对定位（`data-index` + `ref={virtualizer.measureElement}`
    - `transform: translateY(vi.start - scrollMargin)`；`vi.start` 在
      virtual-core 里已含 `scrollMargin`，故减掉；`getTotalSize()` 已扣
      `scrollMargin`）；虚拟行内层加 `pb-4` 行间距（替代 root 的 `space-y-4`，
      仅在虚拟路径生效；间距计入测高）。
  - live tail 行在 spacer 之后常规流渲染（`data-live-tail="true"`，始终挂载）；
    standalone live tail 同样带 `data-message-id` / `data-jump-flash` / flash
    class（与虚拟行、plain 路径一致，跳转/闪框可达）。
  - `scrollMargin` 在 `useLayoutEffect`（每次提交同步）里按
    `computeScrollMargin` 实测，同处同步写 `shouldAdjustScrollPositionOnItemSizeChange`
    谓词与 jump 定位句柄（不在 render 期写 ref）。
- **plain 路径**（无 scrollRef 或 < 24 行）：与改动前逐字节一致——原尾窗
  `WINDOW_STEP=60` / `load-earlier` / R96 展开 / `space-y-4` / standalone
  wrapper 的 `data-message-id` + `data-jump-flash` + flash class。
- 行渲染抽为 `renderStandaloneMessage(message)` / `renderTurnItem(item)`；
  `onContinue` / `onAnswerVersionChange` 仍只给最后一条消息且非流式中。
- `revealMessageRef` 在渲染期赋值为虚拟化定位函数（`findTurnRowIndex` →
  `virtualizer.scrollToIndex(index, { align: 'center' })`），传给
  `useMessageJump`（稳定 `useCallback` 包装，避免 effect 依赖抖动）。

### 2.3 `useMessageJump.ts`（revealMessage 重试 + onJumpSettled）

- 新可选参数 `revealMessage?: (messageId: string) => boolean` 与
  `onJumpSettled?: () => void`。
- 效果改为 rAF `attempt` 循环：目标 `[data-message-id]` 未挂载时，
  `frames < MAX_REVEAL_RETRY_FRAMES(30)` 且 `revealMessage(messageId)` 返回
  true → 调度下一帧重试；命中后沿用原逻辑（heading / highlightQuery 命中滚动
  / `scrollIntoView center` / 派发 scroll 同步粘底状态 / 闪框 1.6s / 调
  `onJumpSettled` / 消费 nonce）。cleanup 取消在途 rAF。
- `onJumpSettled`（MessageList 传入）：`virtualizer.scrollToOffset(当前
scrollTop)` —— reveal 的 `scrollToIndex` 会留下 virtual-core 的 `scrollState`
  （最多 reconcile 5s），用定位后的位置重新锚定让它下一帧收敛清空，避免后续
  行高变化把 heading/命中精确定位拉回"整行居中"。
- 未提供 `revealMessage` 时与改动前一致：**只尝试一帧**，等下一次渲染（跨会话
  跳转的既有语义与测试不变）。

### 2.4 `Chat.tsx`

- `<MessageList ... scrollRef={scrollRef} />`（`scrollRef` 来自
  `useChatStickyScroll` 的滚动容器 ref）。
- 棘轮：Chat.tsx 基线 920 → 921（ratchet 协议单文件条目更新）。

## 三、底部跟随与滚动几何

- ZCode live-tail 模式下 live tail 行在常规流中，流式增量只改其内部布局
  （§249 已使 flush 不重渲染 MessageList）；新一轮出现时旧 live 行转入虚拟列表。
- 虚拟列表 `shouldAdjustScrollPositionOnItemSizeChange`（真实容器距底 ≤ 96px
  或 `distance - delta` ≤ 96px → 补偿）在 estimated → measured 时保持贴底；
  `anchorTo: 'end'`（`scrollEndThreshold: -1`）保留行 key 变化时锚定视口。
  用户离底时不回拉（沿用 `useChatStickyScroll` 的 `wasAtBottomRef` 语义）。
  新轮追加贴底由 `useChatStickyScroll` 的 rAF `scrollTop = scrollHeight` +
  上述谓词测高补偿共同完成（不使用 `followOnAppend`）。
- `useChatStickyScroll` 的 `el.scrollTop = el.scrollHeight`（rAF 合帧）继续
  生效：估计总高滚动到末端后由 `anchorTo: 'end'` 在测高时逐次补齐。
- 回底按钮（sticky sibling）与 `distance <= 96` 判定不变。

## 四、测试

- 新增 `src/widgets/chat/__tests__/messageListVirtualization.test.ts`（5）：
  常量 / 阈值 gate / live-tail 拆分（含单元素与空数组、不可变）/ `findTurnRowIndex`
  （standalone + turn）/ `computeScrollMargin`（含负值夹 0、空元素）。
- 新增 `src/features/chat/__tests__/useMessageJump.reveal.test.tsx`（3）：
  reveal 重试直到挂载后定位并消费；达到 `MAX_REVEAL_RETRY_FRAMES` 后停止
  （精确 30 次）；无 revealMessage 不重试（原语义）。
- 新增 `src/widgets/chat/__tests__/MessageList.virtual.test.tsx`（5，mock
  `@tanstack/react-virtual` + 手工 rAF 队列）：低于阈值走 plain；长会话只挂载
  虚拟行 + live tail（远处历史不进 DOM、无 load-earlier、audit
  `hidden=0`/turns=30、virtualizer 配置断言：anchorTo=end /
  scrollEndThreshold=-1 / 无 followOnAppend）；新轮追加后 live tail 跟随；
  jump 到未挂载行经 `scrollToIndex(9, center)` 挂载、闪框、消费请求并
  `scrollToOffset` 收敛 scrollState；standalone live tail 可跳转闪框且不触发
  scrollToIndex。
- 既有 `MessageList.{test,window,jump,readingP2,readingR2}` 与 Chat 页面
  测试（无 scrollRef 或小会话）保持通过。

## 五、范围与边界

- 仅 Chat 页（`Chat.tsx` 传入 `scrollRef`）；`MessageList` 的其它挂载点与
  单测不传 ref → plain 路径不受影响。
- 虚拟化阈值 24 turn 行：更长会话自动启用，短会话保持原 DOM 结构与行为。
- **行单位是 turn**：单 turn 内数百条消息（agent 轨迹）仍在该行内全量渲染
  （TurnGroup 折叠 + §248 content-visibility 缓解），不在本轮范围。
- 虚拟化固有取舍：滚出 overscan 的行卸载后行内本地 UI 状态（TurnGroup 手动
  折叠/展开、工具卡展开态等）重置；新轮追加时旧 live tail 转入虚拟列表会重挂
  载一次（ZCode 同语义）。
- 未做：跨会话滚动记忆（ZCode `chatSessionScrollMemory`）—— Sage 的
  `useChatStickyScroll` 在切会话时回到默认吸底行为不变；动态测高下「读完
  向上滚」滚动锚定由 `shouldAdjustScrollPositionOnItemSizeChange` 非贴底口径
  承担（首测补偿 + 仅视口上方行 + 回滚方向抑制）。
- 未做：超大单 turn 的消息级拆分/折叠（如需另行处理）。

## 六、评审（code-reviewer）

0 CRITICAL / 1 HIGH / 3 MEDIUM / 6 LOW，处理如下：

- HIGH：live tail standalone 行缺 `data-message-id`/flash wrapper → live tail
  复用与虚拟行一致的 standalone wrapper（并新增测试：standalone live tail 可
  跳转/闪框、不触发 scrollToIndex）。
- MEDIUM：`scrollToIndex` 的 `scrollState` 与后续精确定位冲突 → 新增
  `onJumpSettled` → `scrollToOffset(当前 scrollTop)` 收敛清空。
- MEDIUM：`anchorTo:'end'` 的虚拟距底 `wasAtEnd` 不含 live tail 误判 → 负阈值
  禁用 + 真实容器距底谓词（`distance` / `distance - delta`）。
- MEDIUM：单 turn 巨型会话不覆盖 → 代码注释 + 本文档 §五明确边界。
- LOW：`estimateSize` 模块级常量、`getItemKey` useCallback、ref 赋值移入
  layout effect、plain 路径不重复全量分组、虚拟化固有状态重置写入文档。
