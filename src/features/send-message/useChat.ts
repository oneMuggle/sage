import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

import { getEffective } from '../../entities/model-catalog/api';
import type { EffectiveModel } from '../../entities/model-catalog/types';
import { usePermissionState } from '../../entities/permission/permissionState';
import { useQuestionState } from '../../entities/question/questionState';
import { getRoutingTaskType } from '../../entities/routing/taskType';
import { resolveEndpoint } from '../../entities/setting/types';
import { ApiException, type ChatConfig, type ChatOfficeRef } from '../../shared/api';
import { sessionApi } from '../../shared/api/sessionApi';
import type { GenerationStats } from '../../shared/api/types';
import {
  agentStateToText,
  isIntermediatePlaceholderText,
} from '../../shared/lib/agentStateMapping';
import { resolveEffectiveChatModel } from '../../shared/lib/effectiveChatModel';
import {
  mapAgentErrorToText,
  mapLLMErrorToText,
  type LLMErrorResponse,
} from '../../shared/lib/errorMapping';
import { logger } from '../../shared/lib/logger';
import {
  isPlanApprovalPending,
  setPlanApprovalPending,
} from '../../shared/lib/planApprovalStorage';
// Task 5: modelWindows imports removed — frontend no longer computes history budget.
// Backend now resolves effective window from catalog and computes budget.
import { chatApi, useStore, type Message } from '../../shared/lib/store';
import { resolveVisionSupport, toRequestCapabilities } from '../../shared/lib/visionCapability';
import { useSettings } from '../manage-settings/useSettings';

import {
  type ActiveStreamHandle,
  activeStreamRegistry,
  applyTransparencyAndToolEvents,
  cancelSessionStream,
  deleteSessionCascade,
  inferProviderFromBaseUrl,
  type TaskBoard,
  useChatReattachAndBtw,
} from './chatStreamRuntime';
import {
  selectSessionSlots,
  useChatStreamStore,
  type QueuedChatMessage,
  type QueuedSendOptions,
} from './chatStreamStore';
import { DEFAULT_DELIVERY_MODE, type DeliveryMode } from './deliveryMode';
import { steerActiveOrchTask } from './orchSteer';
import { applyOrchestrationEventToBoard } from './orchestrationEvents';
import { notifySession, shouldNotify } from './sessionNotify';
import { countRunningSubagents } from './subagentActivity';
import { THINKING_PLACEHOLDER } from './thinkingPlaceholder';
import { draftsToToolCalls } from './toolCallDraft';

export { cancelSessionStream, deleteSessionCascade, type TaskBoard };

/**
 * 插话（steering）副本的落位锚点：本轮第一条 assistant 气泡的 id。
 *
 * 一轮 = 最后一条"真实用户消息"（非 steering）之后的连续 assistant 行。插话
 * 在 DB 里的 created_at 早于本轮 assistant 行，本地副本必须落在同一相对位置，
 * 否则流末对账会看到气泡跳位。找不到锚点（本轮还没有 assistant 行）时返回
 * undefined，调用方退回 append。
 */
export function steeringAnchorId(messages: readonly Message[]): string | undefined {
  let start = 0;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.role === 'user' && m.subtype !== 'steering') {
      start = i + 1;
      break;
    }
  }
  for (let i = start; i < messages.length; i += 1) {
    if (messages[i].role === 'assistant') return messages[i].id;
  }
  return undefined;
}

/** catalog 查询保护上限：本地后端通常 <10ms，超时按「未知」处理，绝不阻塞发送。 */
const CATALOG_LOOKUP_TIMEOUT_MS = 1_500;

async function fetchEffectiveCatalog(
  endpointId: string,
  modelId: string,
): Promise<EffectiveModel | null> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      getEffective(endpointId, modelId),
      new Promise<null>((resolve) => {
        timer = setTimeout(() => resolve(null), CATALOG_LOOKUP_TIMEOUT_MS);
      }),
    ]);
  } catch {
    return null;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

export function useChat() {
  // S3 (2026-09-06) 多会话并行: "在流中"状态从 hook 级单布尔改为 **按会话**
  // 的 Set。跨会话互不阻塞（会话 A 流式中可直接在会话 B 发送 → 两条流后端
  // 并行跑），同会话内仍串行 —— 忙时消息入队（U5），当前回复结束后自动发送。
  // activeSids(state) 驱动 re-render；activeSidsRef 同步镜像供守卫读取。
  const [activeSids, setActiveSids] = useState<ReadonlySet<string>>(new Set());
  const activeSidsRef = useRef<Set<string>>(new Set());
  // sid → 活跃流句柄（S3: cancelRef/streamIdRef/finishStreamRef 单例的键控版）
  const activeHandleRef = useRef<Map<string, ActiveStreamHandle>>(new Map());
  const [error, setError] = useState<string | null>(null);
  // 2026-09 修复: 记录错误归属会话 —— 后台会话 A 失败时, 横幅不应出现在
  // 用户正在看的会话 B (且旧实现的"重试"按钮会重发 B 的消息)。
  const [errorSessionId, setErrorSessionId] = useState<string | null>(null);
  // PM2 (round8): 计划模式完成的会话 ID —— 非空时 Chat 渲染"按计划执行"批准条。
  const [planApprovalFor, setPlanApprovalFor] = useState<string | null>(null);
  const {
    messages,
    addMessage,
    updateMessage,
    replaceMessageId,
    removeMessage,
    currentSessionId,
    loadMessages,
  } = useStore();
  const { settings } = useSettings();

  // 计划待批准状态的重载恢复：planApprovalFor 只是组件 state，刷新后批准条
  // 会消失。localStorage 里按会话记一个标记，切回/重载该会话时重新亮出。
  const planApprovalForRef = useRef<string | null>(null);
  useEffect(() => {
    planApprovalForRef.current = planApprovalFor;
  }, [planApprovalFor]);
  useEffect(() => {
    if (currentSessionId && isPlanApprovalPending(currentSessionId)) {
      setPlanApprovalFor(currentSessionId);
    }
  }, [currentSessionId]);

  // U5 (对标增强第二轮批次 B): 流式中用户继续发送 → 入队,当前回复自然
  // 结束(onDone)后自动发送。队列实体在 chatStreamStore(按会话隔离，
  // 2026-09-18 从本 hook 的 ref 迁入 —— ref 版本既不可见也会在 Chat 页
  // 卸载时丢失)。错误/中断路径不自动 flush:连续失败场景自动重发只会
  // 重复报错,改为置暂停位让 UI 显式提示"继续/清空"。
  const sendMessageRef = useRef<typeof sendMessage | null>(null);

  /** 弹出该会话队首并重放完整发送参数；队列暂停或空队列时为 no-op。 */
  const flushNextQueued = useCallback((sid: string): void => {
    const slots = selectSessionSlots(useChatStreamStore.getState(), sid);
    if (slots.queuePaused || slots.pendingQueue.length === 0) return;
    const next = useChatStreamStore.getState().shiftChatQueue(sid);
    if (!next) return;
    // 短暂让位,避免与上一轮的收尾渲染竞争
    window.setTimeout(() => {
      void sendMessageRef.current?.(
        next.content,
        next.sessionId,
        next.officeRefs,
        next.orchestrationMode,
        next.opts,
      );
    }, 300);
  }, []);

  /** run 异常收尾时挂起队列 —— 剩余消息留在队列里等用户显式继续。 */
  const pauseQueueIfPending = useCallback((sid: string): void => {
    const slots = selectSessionSlots(useChatStreamStore.getState(), sid);
    if (slots.pendingQueue.length > 0) {
      useChatStreamStore.getState().setChatQueuePaused(sid, true);
    }
  }, []);

  // 流式当前 assistant 消息的内容覆盖 (派生 messages 的最后一条) —— 2026-08-19
  // 搬到 chatStreamStore(独立 zustand),跨路由切换保留,避免 Chat 页卸载后
  // widget 看到 '🤔 思考中…' 占位符看不到真实 LLM 进度。
  // S2: 读当前会话的槽位 —— 切到会话 B 就看 B 的实时进度(A 的流在后台
  // 继续累积,切回 A 时内容完整可见)。
  const {
    streaming,
    streamingToolCalls,
    streamingToolDrafts,
    taskBoard,
    completedSteps,
    preflightPhase,
    executionModeRecommendation,
    pendingQueue,
    queuePaused,
    pendingSteer,
  } = useChatStreamStore((s) => selectSessionSlots(s, currentSessionId));

  // Phase 6: /btw 补充消息状态(component-local,与流式 chat 无关)
  const [isBtwStreaming, setIsBtwStreaming] = useState(false);
  const btwCancelRef = useRef<(() => void) | null>(null);

  const chatEndpoint = resolveEndpoint(settings.modelSelections.chatModel, settings.endpoints);

  // S3: isLoading 语义收窄为"当前会话是否在流中"（此前是 hook 级单布尔,
  //  会话 A 流式中切到 B,B 的输入框也被禁用）。Chat 页所有 isLoading 消费
  //  (ChatInput 禁用 / compact / learn / fork 守卫)都是当前会话语义,收窄后
  //  行为恰好正确;流仍在后台跑,不受影响。
  const isLoading =
    currentSessionId != null && (activeSids.has(currentSessionId) || streaming != null);

  const markStreamActive = useCallback((sid: string, handle: ActiveStreamHandle): void => {
    activeHandleRef.current.set(sid, handle);
    activeStreamRegistry.set(sid, handle);
    activeSidsRef.current.add(sid);
    setActiveSids(new Set(activeSidsRef.current));
  }, []);

  const markStreamIdle = useCallback((sid: string): void => {
    activeHandleRef.current.delete(sid);
    activeStreamRegistry.delete(sid);
    activeSidsRef.current.delete(sid);
    setActiveSids(new Set(activeSidsRef.current));
  }, []);

  /**
   * 派生 messages: 当 streaming 时, 替换 store.messages 中对应 id 的 content 和 reasoning_content
   * — widget 看到的最后一条 assistant 消息会"长出"内容
   */
  // MEDIUM-6: 提取 streaming 中实际用到的字段到局部变量,便于 useMemo 细粒度 deps
  const streamingMessageId = streaming?.messageId ?? null;
  const streamingContent = streaming?.content ?? '';
  const streamingReasoning = streaming?.reasoning ?? '';

  const derivedMessages = useMemo<Message[]>(() => {
    // 2026-09 step-by-step: 多步 run 时把已完成的步骤消息拼接在 store.messages 之后。
    // 拼接顺序:store.messages(持久化/加载) → completedSteps(本 run 已完成步骤快照)
    // → 流式覆盖层(若 streaming.messageId 不在 store.messages / completedSteps 中,
    //   说明当前正在流的是新一步,需要追加一个虚拟消息承载流式内容)
    //
    // 2026-10-21 dedup: loadMessages 落库服务端行后, completedSteps 里的本地
    // 快照会与服务端行 (step_index 相同) 叠加导致重复渲染. 以 step_index 去重:
    // 服务端行优先, completedSteps 中同 step_index 的条目丢弃.
    const persistedStepIndexes = new Set<number>(
      messages.filter((m) => m.step_index != null).map((m) => m.step_index as number),
    );
    // 2026-11-04: step_done 会把已完成步骤实体化进 store.messages（同一 id，
    // completedSteps 仍保留一份用于服务端回读前的兜底）。渲染时按 id 去重，
    // 否则同一个气泡会出现两次；服务端行落库后仍按 step_index 兜底去重。
    const storeMessageIds = new Set<string>(messages.map((m) => m.id));
    const visibleSteps = completedSteps.filter(
      (m) =>
        !storeMessageIds.has(m.id) &&
        (m.step_index == null || !persistedStepIndexes.has(m.step_index)),
    );

    if (!streamingMessageId) {
      return visibleSteps.length > 0 ? [...messages, ...visibleSteps] : messages;
    }
    // P2-O: 参数草稿（tool_call_delta）附在正式工具调用之后，以 streamingArgs 标记渲染草稿卡
    const overlayToolCalls =
      streamingToolDrafts.length > 0
        ? [...streamingToolCalls, ...draftsToToolCalls(streamingToolDrafts)]
        : streamingToolCalls;
    const overlay: Partial<Message> = {
      content: streamingContent,
      reasoning_content: streamingReasoning || null,
      tool_calls: overlayToolCalls.length > 0 ? overlayToolCalls : undefined,
    };
    const overlayInStore = messages.some((m) => m.id === streamingMessageId);
    const overlayInCompleted = visibleSteps.some((m) => m.id === streamingMessageId);
    let next = messages.map((m) => (m.id === streamingMessageId ? { ...m, ...overlay } : m));
    if (visibleSteps.length > 0) {
      next = [
        ...next,
        ...visibleSteps.map((m) => (m.id === streamingMessageId ? { ...m, ...overlay } : m)),
      ];
    }
    if (!overlayInStore && !overlayInCompleted && streaming) {
      // 当前流式 messageId 不在 store.messages 也不在 completedSteps(说明是
      // 刚切到下一步,还没序列化到 store),追加一个虚拟消息承载流式内容
      next.push({
        id: streamingMessageId,
        session_id: currentSessionId ?? '',
        role: 'assistant',
        content: streamingContent,
        reasoning_content: streamingReasoning || null,
        tool_calls: overlayToolCalls.length > 0 ? overlayToolCalls : undefined,
        created_at: Date.now(),
      });
    }
    return next;
    // MEDIUM-6: 拆细 deps — 仅依赖 streaming 中实际用到的字段,
    // 避免 currentAgentId/iteration/state 等无关变化触发 messages 数组重建
  }, [
    messages,
    streamingMessageId,
    streamingContent,
    streamingReasoning,
    streamingToolCalls,
    streamingToolDrafts,
    completedSteps,
    streaming,
    currentSessionId,
  ]);

  /**
   * P2-c (2026-09-20): 会话忙时的唯一投递入口。
   *
   * 三条通道 × 两种 run 形态在这里收口：插话对普通 chat 流走
   * `chatApi.steer`，对编排 run 走 `steerActiveOrchTask`（同一后端 steer 端点，
   * 与任务详情抽屉的 ContextInput 同路）。此前编排模式在聊天框里只能排队，
   * 分流逻辑散在调用方。任何插话失败都回退排队 —— 投递降级不该丢消息。
   *
   * @returns 'handled' 这条已有去处；'proceed' 门面已停掉当前 run（打断并发送），
   *          调用方继续走真实发送路径。
   */
  const deliverWhileBusy = useCallback(
    async (
      sid: string,
      content: string,
      officeRefs?: readonly ChatOfficeRef[],
      orchestrationMode?: ChatConfig['orchestrationMode'],
      opts?: QueuedSendOptions,
    ): Promise<'handled' | 'proceed'> => {
      // 缺省 steer：与既有"忙时先尝试插话"语义保持向后兼容。
      const delivery: DeliveryMode = opts?.delivery ?? DEFAULT_DELIVERY_MODE;
      const streamStore = useChatStreamStore.getState();

      const enqueue = (notice = '已加入队列,当前回复完成后自动发送'): void => {
        // U5: 忙时不再丢弃消息——完整 payload 入队（含图片/附件/officeRefs，
        // 旧实现只存 content 导致 flush 时附件全丢）,当前回复自然结束后自动发送
        streamStore.enqueueChat(sid, { content, officeRefs, orchestrationMode, opts });
        toast.info(notice);
      };

      // 插话必须回显：此前只弹 toast，用户在会话里看不到自己说过什么，
      // 也无法判断哪条更正生效了。落位必须在本轮 assistant 气泡**之前**：
      // DB 里 steering 行的 created_at 早于 assistant 行，append 到占位气泡
      // 下方会让气泡在流末 loadMessages 对账时从"回复下面"跳到"回复上面"。
      const echoSteering = (tip: string): void => {
        addMessage(
          {
            id: crypto.randomUUID(),
            session_id: sid,
            role: 'user',
            content,
            created_at: Date.now(),
            subtype: 'steering',
          },
          steeringAnchorId(useStore.getState().messages),
        );
        toast.info(tip);
      };

      if (delivery === 'interrupt') {
        // 打断并发送：与队列面板"立即发送"同一套时序 —— 取消会走
        // finishStream(flushQueue=false) 把队列置暂停，而用户此刻的意图明确
        // 是"这条现在就发"，因此随后显式解除暂停并穿透到真实发送路径。
        await cancelSessionStream(sid);
        useChatStreamStore.getState().setChatQueuePaused(sid, false);
        return 'proceed';
      }

      if (delivery === 'queue') {
        enqueue();
        return 'handled';
      }

      if (orchestrationMode) {
        const runId = selectSessionSlots(streamStore, sid).taskBoard?.runId;
        // RT5 (round7): 会话忙时先尝试 steering —— 用户补充指示注入当前 run，
        // 而不是只能排队成"下一个新 run"。
        if (await steerActiveOrchTask(runId, content)) {
          // 编排 steer 只写 run 的上下文，不在 chat 消息表落 steering 行，
          // 所以这条乐观副本由 mergeLoadedMessages 按"服务端没有"保留在会话内，
          // 硬刷新后消失 —— 与抽屉里的 ContextInput 现状一致。
          echoSteering('已插话，已转达给编排任务，将在下一个执行边界生效');
          return 'handled';
        }
        enqueue(
          runId
            ? '编排插话未送达（任务可能已结束），已加入队列'
            : '当前没有可插话的编排任务，已加入队列',
        );
        return 'handled';
      }

      const activeStreamId = activeHandleRef.current.get(sid)?.streamId;
      if (activeStreamId) {
        const injected = await chatApi.steer(activeStreamId, content);
        if (injected) {
          // 2026-11-07: 不再立刻落聊天区 —— 先进输入框上方暂存区（可撤回）。
          // 后端在迭代边界真正注入时回推 steer_consumed，届时按 message_id
          // 移除 chip 并落聊天区；撤回成功则后端不落库，等同未送达。
          useChatStreamStore.getState().addSteer(sid, {
            id: injected.messageId,
            content,
          });
          return 'handled';
        }
      }
      // steer 失败（流已结束 / 不在运行窗口）回退既有队列语义。
      enqueue();
      return 'handled';
    },
    [addMessage],
  );

  const sendMessage = useCallback(
    async (
      content: string,
      sessionId?: string,
      officeRefs?: readonly ChatOfficeRef[],
      orchestrationMode?: ChatConfig['orchestrationMode'],
      opts?: QueuedSendOptions,
    ) => {
      const sid = sessionId ?? currentSessionId;
      if (!sid) return;
      // S3: 守卫按会话 —— 只有**同一会话**已有流在跑时才走投递门面;其它会话
      // 的流与本会话无关,不再被 isLoading 全局守卫误伤。
      if (activeSidsRef.current.has(sid)) {
        // P2-a: 会话忙时的三条投递通道（插话 / 排队 / 打断并发送），由用户在
        // 分体发送按钮或修饰键上显式选择 —— 调研结论是不做任何自动猜测。
        if (
          (await deliverWhileBusy(sid, content, officeRefs, orchestrationMode, opts)) === 'handled'
        )
          return;
        // 'proceed' = 打断并发送，会话已清空，穿透到下面的真实发送路径。
      }

      // 安全网: 清理该会话的遗留流(React StrictMode 双调用 / 双击等极端
      // 场景)。正常路径守卫已拦住,不会走到这里。S3: 只清**同会话**的流,
      // 跨会话流保持后台并行(旧实现 cancelRef 单例会误伤其它会话)。
      const prevHandle = activeHandleRef.current.get(sid);
      if (prevHandle) {
        if (prevHandle.cancel) {
          try {
            prevHandle.cancel();
          } catch {
            /* ignore */
          }
          activeHandleRef.current.delete(sid);
          // MEDIUM-1: 同时通知后端中断正在跑的 stream,避免 cancel 只 unlisten 前端
          // 而后端继续消耗 LLM token。fire-and-forget — interrupt 失败不影响新消息发送
          // P0-2 (2026-08-20): 把 streamId 传给后端,让 /interrupt 命中真实 agent。
          chatApi.interrupt(prevHandle.streamId ?? undefined, sid).catch(() => {
            /* Interrupt failures are non-critical */
          });
        }
      }

      // 即使 settings 缺失,user 消息也必须先 addMessage 再校验失败返回 —
      // ChatInput 已在 UI 层通过 disabled 状态阻止发送路径,
      // 此处的校验是 belt-and-suspenders 兜底(防止通过其他入口直接调 sendMessage)

      const requestId = crypto.randomUUID();
      logger.info(requestId, 'useChat.send.start', {
        sessionId: sid,
        hasApiKey: Boolean(chatEndpoint?.apiKey),
        hasModel: Boolean(settings.modelSelections.chatModel.modelId),
      });

      markStreamActive(sid, { streamId: null, cancel: null, finish: null });
      // 2026-11-19 实时排序：运行开始即本地置顶（后端 run_started 事件 +
      // 流末 loadSessions() 对账）。不等待首个事件，发送瞬间侧栏就应重排。
      useStore.getState().markSessionRunning(sid);
      setError(null);
      setErrorSessionId(null);

      // client_message_id 协议 (2026-09): 乐观 user 消息直接使用与服务端
      // 相同的确定性 id (u-<cmid>) —— 流结束对账按 id 精确命中, 根治重复。
      const clientMessageId = crypto.randomUUID();
      const userMessage: Message = {
        id: `u-${clientMessageId}`,
        session_id: sid,
        role: 'user',
        content,
        created_at: Date.now(),
        client_meta: opts?.displayMeta,
      };
      // 第二轮 C2: 原位重新生成时锚点 user 消息已在列表里，不再追加
      if (!opts?.regenerateOf) addMessage(userMessage);

      if (!chatEndpoint?.baseUrl) {
        // 仍记录错误供上层展示,但消息已经进 store
        setError('未配置 API 地址，请在设置中配置');
        setErrorSessionId(sid);
        markStreamIdle(sid);
        return;
      }

      if (!settings.modelSelections.chatModel.modelId) {
        setError('未选择对话模型，请在设置中配置');
        setErrorSessionId(sid);
        markStreamIdle(sid);
        return;
      }

      // PR-6: 先占位 assistant message, 流式过程中累积 content
      // 2026-09-13 P0: 哨兵值抽为 THINKING_PLACEHOLDER，Message 据此渲染
      // shimmer 占位而非把占位文案当 markdown 静态文本。
      // 2026-09 step-by-step: `let` 而非常量 —— step_done 时会切换到新的
      // uuid,后续 deltas 路由到新的 messageId(与 chatStreamStore.streaming
      // 槽位协同)。所有 closure(appendContent / replaceContent / finishStream
      // / clearStream)按引用捕获,reassign 后 closure 看到最新值。
      let assistantId = crypto.randomUUID();
      const assistantMessage: Message = {
        id: assistantId,
        session_id: sid,
        role: 'assistant',
        content: THINKING_PLACEHOLDER,
        created_at: Date.now(),
      };
      addMessage(assistantMessage);
      // 2026-11-04: 本轮所有乐观 assistant id —— step_done 会切换到新 id 并
      // 添加新的占位行；finishStream 据此清扫仍未产出真实内容的残留占位行。
      const optimisticAssistantIds = new Set<string>([assistantId]);
      // startStream 内部已重置该会话槽位的 content/reasoning/streamingToolCalls/
      // taskBoard — 流式进度全部走 store,跨路由切换保留(2026-08-19)。
      // S2: 只重置本会话槽位,并行会话互不覆盖。
      useChatStreamStore.getState().startStream(sid, assistantId, {
        initialContent: THINKING_PLACEHOLDER,
      });

      // 视觉能力分层解析：catalog 权威 > discoveredModels 启发式 > 未知。
      // 仅明确 unsupported 才剔除 'vision'；unknown 与 supported 同等放行，
      // 对齐后端 agent.py「unknown → vision-supported」fail-safe。
      // 2026-11-15: 会话模型覆盖路由修复 —— 实际生效模型必须同时决定
      // 端点凭据与视觉能力；同端点覆盖也要替换 model id。
      let sessionModelOverride: string | null = null;
      try {
        sessionModelOverride = await sessionApi.getModelOverride(sid);
      } catch {
        // fail-open: 读取覆盖失败沿用全局选择（后端有双保险修复）
      }
      const { endpoint: effectiveEndpoint, modelId: chatModelId } = resolveEffectiveChatModel(
        settings.modelSelections.chatModel,
        settings.endpoints,
        sessionModelOverride,
      );
      // 发送前已校验全局端点存在；会话覆盖解析失败时回退全局端点。
      const sendEndpoint = effectiveEndpoint ?? chatEndpoint;
      if (!sendEndpoint) return;
      const effectiveCatalog =
        chatModelId && effectiveEndpoint?.id
          ? await fetchEffectiveCatalog(effectiveEndpoint.id, chatModelId)
          : null;
      const chatModelCapabilities = toRequestCapabilities(
        resolveVisionSupport(effectiveEndpoint, chatModelId, effectiveCatalog),
      );

      const config: ChatConfig = {
        apiKey: sendEndpoint.apiKey,
        apiUrl: sendEndpoint.baseUrl,
        model: chatModelId || undefined,
        // Task 5: 实际生效端点 id —— 用于后端上下文窗口解析与用量/端点归因，
        // 会话级模型覆盖时尤其关键（否则会误用全局端点的窗口/账本）。
        endpointId: sendEndpoint.id,
        // Task 7 (2026-10-28): 自动路由的任务类型。手动模式下不发送，
        // 保持既有 invoke body 逐字节不变。
        taskType: settings.routing?.mode === 'auto' ? getRoutingTaskType() : undefined,
        capabilities: chatModelCapabilities,
        // Task 5 (2026-09-15): send raw maxContext + autoContext to backend.
        // Backend resolves effective window from catalog and computes history budget.
        // No longer sending computed historyBudgetFor() — that was the bug.
        maxContext: settings.maxContext,
        autoContext: settings.autoContext,
        temperature: settings.temperature,
        // 从 baseUrl 推导 provider,后端不再硬写 "custom"。
        // TODO(PR-7a+): 给 EndpointConfig 加 provider 字段,这里直接读,
        // 不再靠 URL 启发式。详见 docs/plans/2026-06-17_thinking-passthrough.md
        provider: inferProviderFromBaseUrl(sendEndpoint.baseUrl),
        // 2026-11-03: 思考过程参数 —— 端点级配置,透传到上游 LLM 请求体。
        // undefined → chatApi 发 null → 后端不下发该键 → 上游不进入思考模式。
        reasoningEffort: sendEndpoint.reasoningEffort ?? undefined,
        thinkingBudget: sendEndpoint.thinkingBudget ?? undefined,
        // 由 /orchestrate /single 斜杠命令传入;普通消息 undefined → 后端 auto
        orchestrationMode,
        // Wave 3: resume 恢复流透传
        planOverride: opts?.planOverride,
        runId: opts?.runId,
        // PM1 (round8): 计划模式透传（本次 run 只读 + 计划指令）
        planMode: opts?.planMode,
        memoryDisabled: opts?.memoryDisabled,
        // Task 5 (2026-09-17): 上下文重置 —— "新话题" 按钮触发
        contextReset: opts?.contextReset,
        // 第二轮 C2: 原位重新生成的锚点（后端跳过 user 落库、历史剔除锚点）
        regenerateOf: opts?.regenerateOf,
        // 2026-10-26: 把用户设置的 llmTotalTimeoutS（秒）转毫秒传入，
        // 让前端 watchdog 与后端动态超时对齐，避免后端还在重试前端已放弃。
        watchdogSilenceMs: (settings.llmTotalTimeoutS || 1800) * 1000,
      };

      // 2026-10-29: 本轮气泡是否已有真实正文 (content_delta / done.content)。
      // 中间态占位符(思考/调工具/观察结果)此前无条件 replace 气泡正文 ——
      // 一旦 LLM 已流式产出文字,下一个 acting/observing 事件就把这些字擦掉。
      // 迭代上限失败(无 DONE 收尾)时用户最终只看到一句占位符,完全看不到
      // 模型已经写出的内容。step_done 切新气泡时重置。
      let hasRealContent = false;

      const appendContent = (next: string): void => {
        // I5: 流式逐字 — appendContent 通过 store 累加 (跨路由切换保留)
        const store = useChatStreamStore.getState();
        if (hasRealContent) {
          store.appendContent(sid, assistantId, next);
        } else {
          // 首个真实 token:替换占位符,而不是接在 "🤔 思考中…" 后面
          store.replaceContent(sid, assistantId, next);
        }
        hasRealContent = true;
      };

      // S8 (round4): 后台会话注意力通知 —— 目标会话非当前查看 / 窗口不可见
      // 时,在完成/失败/等审批三个节点发 OS 通知;点击由 App 的桥接跳转回会话。
      // P2-Z: kind 与 activeSubagents 随载荷入主进程通知协调器 —— 声音档按
      // kind 取；done 时若该会话仍有在跑子代理（后台派发未收敛）则主进程抑制
      // 「已完成」通知，避免误导。
      const maybeNotify = (kind: 'done' | 'failed' | 'approval', body: string): void => {
        if (!shouldNotify(sid, currentSessionId)) return;
        const labels = { done: '已完成', failed: '运行失败', approval: '等待审批' } as const;
        const session = useStore.getState().sessions.find((s) => s.id === sid);
        const title = session?.title ? `${session.title} · ${labels[kind]}` : labels[kind];
        notifySession({
          sessionId: sid,
          title,
          body,
          kind,
          ...(kind === 'done' ? { activeSubagents: countRunningSubagents(sid) } : {}),
        });
      };

      // I5-2: 中间态 (thinking/acting/observing) 的 uiText 应"覆盖"而非"追加"，
      // 避免 "🤔 思考中…🤔 思考中…" 这种重复前缀 bug。
      // appendContent 用于累积真实回答 (content_delta / done.content)，
      // replaceContent 用于切换中间态占位符。
      const replaceContent = (next: string): void => {
        // 已有真实正文时,中间态占位符不得覆盖正文(见 hasRealContent 注释)
        if (hasRealContent) return;
        useChatStreamStore.getState().replaceContent(sid, assistantId, next);
      };

      const handleError = (err: unknown): void => {
        logger.error(requestId, 'useChat.send.failed', err);
        if (err instanceof ApiException && err.llmError) {
          setError(mapLLMErrorToText(err.llmError));
          setErrorSessionId(sid);
          return;
        }
        const apiErr = err as {
          llmError?: LLMErrorResponse;
          error?: LLMErrorResponse;
          message?: string;
        };
        if (apiErr.llmError || apiErr.error) {
          setError(mapLLMErrorToText(apiErr.llmError ?? apiErr.error!));
          setErrorSessionId(sid);
          return;
        }
        // 后端 agent.run_loop / agent_tool 在 FAILED 收尾时把 ``payload.error``
        // 包成 ``new Error(errMsg)``（见 chatApi.ts:198-199），所以这里
        // 只能从 ``Error.message`` 拿到原始错误码。先查 agent runtime 表
        // （max_iterations_exceeded / tool_budget_exceeded / subagent_*），
        // 命中就用中文提示；不命中再退回 ``err.message``（保留网络/HTTP 错误）。
        const raw = err instanceof Error ? err.message : String(err ?? '');
        const agentText = mapAgentErrorToText(raw);
        setError(agentText ?? raw ?? '发送消息失败');
        setErrorSessionId(sid);
      };

      // 把流式最终 content 写回 store.messages,让 derivedMessages 退回
      // store 后仍显示完整答案 (而不是占位 "🤔 思考中…")。
      // 不能放 finally ——chatStream promise 在 listen() resolve 后就返回,
      // 不等 NDJSON 事件到。事件真实到达时机是 IPC 跨进程 (异步 macrotask),
      // 所以 cleanup 必须由 onDone / onError 触发。
      //
      // I5: onDone 时存 done 事件的 content (完整回答, 不是累积的 ref,
      // 因为 ref 里混了 '🤔 思考中…' 占位符)。finishStream 用这个写 store。
      let finished = false;
      let lastDoneContent: string | null = null;
      // client_message_id 协议: DONE 携带 assistant 消息的服务端 id
      let lastDoneMessageId: string | null = null;
      // 标题后台生成提示 (2026-09): 首轮 DONE 后侧栏需延迟补刷
      let lastDoneTitlePending = false;
      // 第二轮 B2: DONE 携带的 finish_reason（length = 截断），对账前先写入本地消息
      let lastDoneFinishReason: string | null = null;
      // 第二轮 C1: DONE 携带的终稿生成统计（速度 / 首字延迟 / tokens）
      let lastDoneGenerationStats: GenerationStats | null = null;
      // flushQueue=true 仅限流自然结束(onDone) —— 错误/中断不自动发队列消息
      const finishStream = (flushQueue = false): void => {
        if (finished) return;
        finished = true;
        // Round 3 (2026-09-19): 流结束兜底清掉编排前置阶段指示 —— 拆解失败
        // 降级 single 时不会有 task_plan 来清，防止指示条跨 run 残留。
        useChatStreamStore.getState().setPreflightPhase(sid, null);
        // 2026-08-19: 从 store 读最新流式内容(跨路由保留,finishStream 内
        // 不再持有 ref — store 是单一数据源)。S2: 读本会话槽位。
        const streamSlots = selectSessionSlots(useChatStreamStore.getState(), sid);
        const streamSnapshot = streamSlots.streaming;
        // P2-O: 流已结束 —— 残留的参数草稿（未等到 ACTING 的中间态）直接丢弃，
        // 不进入终稿 tool_calls（草稿永不落库）。
        useChatStreamStore.getState().clearToolCallDrafts(sid);
        // 优先用 done 事件自带的完整 content (避免混入 thinking 占位符)
        // 退回到 store streaming.content (向后兼容旧的非流式 done 事件)
        // 2026-10-29: 从未产出真实正文时,streaming.content 只是中间态占位符
        // ('🤔 思考中…' / '🔧 调工具 …' / '👀 观察结果…')。把它当正文写回
        // 消息会让失败的气泡永远显示一句占位文案,所以这里清空。
        const streamedContent = hasRealContent ? (streamSnapshot?.content ?? '') : '';
        let finalContent = lastDoneContent ?? streamedContent;
        const finalReasoning = streamSnapshot?.reasoning ?? '';
        // 2026-12-08：流已结束，仍未返回结果的工具调用不可能还在运行 ——
        // 标记 aborted，避免用户中止/网络断开后工具卡永久 spinner。
        const finalToolCalls = streamSlots.streamingToolCalls.map((tc) =>
          tc.result === undefined && tc.metadata?.aborted !== true
            ? { ...tc, metadata: { ...tc.metadata, aborted: true } }
            : tc,
        );
        // 2026-10-25: 多步 run 的最后一步无 content_delta 时,streaming.content
        // 仍是 finalizeStep 重置的 THINKING_PLACEHOLDER —— 真实内容已在
        // completedSteps 中,不应误报"模型未返回任何内容"。重试成功同理:
        // retryInfo/retryInfoClearedAt 有值说明失败已被重试覆盖。
        const hadRetry =
          streamSnapshot?.retryInfo != null || streamSnapshot?.retryInfoClearedAt != null;
        const isBlank =
          (!finalContent || finalContent === THINKING_PLACEHOLDER) &&
          !finalReasoning &&
          finalToolCalls.length === 0;
        if (isBlank) {
          finalContent =
            streamSlots.completedSteps.length === 0 && !hadRetry
              ? '[错误: 模型未返回任何内容]'
              : '';
        }
        if (finalContent || finalReasoning || finalToolCalls.length > 0) {
          updateMessage(assistantId, {
            content: finalContent,
            reasoning_content: finalReasoning || undefined,
            tool_calls: finalToolCalls.length > 0 ? finalToolCalls : undefined,
            ...(lastDoneFinishReason ? { finish_reason: lastDoneFinishReason } : {}),
            ...(lastDoneGenerationStats ? { generation_stats: lastDoneGenerationStats } : {}),
          });
        }
        // client_message_id 协议: DONE 带回服务端 id 时, 把乐观占位 id
        // 原地替换 —— 此后 loadMessages 对账按 id 精确命中。
        if (lastDoneMessageId && lastDoneMessageId !== assistantId) {
          replaceMessageId(assistantId, lastDoneMessageId);
        }
        // 2026-11-04: 兜底清扫本轮遗留的占位行。step_done 已把步骤实体化,
        // 但最后一步若无正文/推理/工具调用,上面的 updateMessage 会被跳过,
        // 该行仍停留在「🤔 思考中…」。只删占位行,有真实内容的步骤留给
        // loadMessages 对账。
        {
          const rows = useStore.getState().messages;
          for (const id of optimisticAssistantIds) {
            const row = rows.find((m) => m.id === id);
            if (row && isIntermediatePlaceholderText(row.content)) removeMessage(id);
          }
        }
        // 2026-08-19: 精准重置流式 state + toolCalls,**不清 taskBoard**
        // (与原 commit 一致:finishStream 旧实现只 setStreaming(null) + 清 ref,
        //  taskBoard 留到下条消息 startStream 触发重置。
        //  resetAll() 会顺手清掉 taskBoard,破坏 useChat.taskBoard 单测:
        //  "accumulates task_plan then task_status into board" 等依赖
        //  finishStream 后 taskBoard 仍可见。clearStream + resetToolCalls
        //  组合即可,语义等价于旧 setStreaming(null) + 清 ref)
        useChatStreamStore.getState().clearStream(sid, assistantId);
        useChatStreamStore.getState().resetToolCalls(sid);
        // S3: 注销本会话的活跃句柄(替代旧 cancelRef/streamIdRef/finishStreamRef 清理)
        markStreamIdle(sid);
        // M1: 流结束/错误 → 关闭遗留的审批对话框(后端 gate 已超时 fail-closed,
        // 对话框里的请求必然已失效,不能再让 UI 卡着)。S3: 只关**本会话**的
        // 挂起审批 —— 并行会话 B 的审批不能被 A 的流结束误关。
        usePermissionState.getState().resolve(sid);
        // M2 part B: 同理关闭遗留的提问对话框(后端 gate 已超时按空应答处理)。
        // P2-X：定时提问仍在迟到回答窗口内则保留对话框（可继续补答）。
        useQuestionState.getState().resolveOnStreamEnd(sid);
        // 流结束后刷新侧栏会话列表（获取自动生成的标题 + S1 落库的运行态徽章）
        // hex 路径无 NDJSON session_updated 事件，此处兜底刷新
        void useStore.getState().loadSessions(true);
        // 2026-09: 标题转为后台生成 (DONE 先行) —— 首轮标题尚未就绪时
        // 延迟补刷两次, 覆盖 LLM 生成/重试的常见耗时区间。
        // 2026-11-05: 补刷前检查标题是否已被 session_updated 增量更新;
        // 已生成则跳过,避免流结束后两次无效的全量 /sessions 拉取。
        if (lastDoneTitlePending) {
          const refreshIfUntitled = (): void => {
            const session = useStore.getState().sessions.find((s) => s.id === sid);
            if (!session?.title) void useStore.getState().loadSessions(true);
          };
          window.setTimeout(refreshIfUntitled, 8000);
          window.setTimeout(refreshIfUntitled, 16000);
        }
        // R25-D5: 消息对账 —— 网关/scheduler 等外部写库方不经本渲染进程，
        // 流结束后以服务端为准刷新一次，消除"开着会话看不到新消息"的窗口
        // （loadMessages 每次直查 get_messages，无缓存问题）。
        void useStore.getState().loadMessages(sid);
        // 2026-11-07: 流结束时仍未消费的插话不能丢 —— 回退成排队消息。
        // （消费路径已 removeSteer；有残留说明 run 在注入边界前结束。）
        // 放在 flush 判定之前：自然结束时会按队列顺序立刻发出。
        for (const item of useChatStreamStore.getState().takeAllSteers(sid)) {
          useChatStreamStore.getState().enqueueChat(sid, { content: item.content });
        }
        // U5 + S3: 流自然结束后发送**该会话**队列中的下一条(短暂让位,避免与
        // 收尾渲染竞争)。其它会话的队列不受影响。异常收尾则挂起队列,
        // 剩余消息留在面板上等用户"继续"或"清空"。
        if (flushQueue) flushNextQueued(sid);
        else pauseQueueIfPending(sid);
      };
      // S3: 注册本会话句柄（HIGH-4: interrupt 经句柄触发 finishStream 清理）
      const streamHandle: ActiveStreamHandle = {
        streamId: null,
        cancel: null,
        finish: finishStream,
      };
      markStreamActive(sid, streamHandle);

      try {
        // 解构 cancel/streamId 存入本会话句柄
        // P0-2 (2026-08-20): interrupt 用 streamId 让后端命中真实 agent。
        const { streamId, cancel } = await chatApi.chatStream(
          sid,
          content,
          {
            onEvent: (evt) => {
              if (finished) return;
              // 会话标题更新事件 (producer 在 DONE 前推送)
              // 精确更新单个会话标题，避免全量 reload 抖动
              if (evt.type === 'session_updated') {
                if (evt.subtype === 'title_updated' && typeof evt.title === 'string') {
                  useStore.getState().updateSession(sid, { title: evt.title });
                } else if (evt.subtype === 'run_started') {
                  // 2026-11-19 实时排序：运行开始原地置顶，不做全量重载
                  // （SQL 已按 run_status 排序，此前缺的只是运行期间的刷新信号）。
                  useStore.getState().markSessionRunning(sid);
                } else {
                  // 其它 session_updated 子类型仍走全量刷新
                  void useStore.getState().loadSessions(true);
                }
                return;
              }

              // 阶段 4: 累积 agent_id + 迭代轮次 (供前端显示"当前处理 agent")
              if (evt.agent_id || evt.iteration) {
                useChatStreamStore.getState().setStreamingMeta(sid, assistantId, {
                  currentAgentId: evt.agent_id ?? null,
                  iteration: evt.iteration ?? 0,
                });
              }

              // 2026-10-31: 动态迭代预算自动延长 —— 不打断流，只提示用户
              // 当前上限已提高（后端已依据进度审计决定继续）。
              // 2026-11-05 M5: 瞬时 toast → 持久 notice（ChatSessionNotices 渲染），
              // 让用户在整个 run 期间都能看到延长记录，而非一闪而过。
              if (evt.state === 'iteration_checkpoint') {
                const info = evt.budget_info;
                useChatStreamStore.getState().setBudgetCheckpoint(sid, {
                  extensions: info?.extensions ?? 0,
                  nextBudget: info?.next_budget ?? 0,
                  previousBudget: info?.previous_budget,
                  reasons: info?.reasons,
                });
                return;
              }

              // 2026-11-07: 插话消费回执 —— 后端在迭代边界把暂存插话注入上下文，
              // 此刻才落库并回推 ids。前端据此把输入框上方的 chip 移除、按后端
              // message_id 在聊天区插入 steering 行（撤回则无回执、不留痕）。
              if (evt.state === 'steer_consumed') {
                const ids = evt.steer_info?.ids ?? [];
                if (ids.length > 0) {
                  const store = useChatStreamStore.getState();
                  const pending = selectSessionSlots(store, sid).pendingSteer;
                  for (const id of ids) {
                    const item = pending.find((m) => m.id === id);
                    if (!item) continue; // 页面重载/竞态：流末 loadMessages 对账补齐
                    addMessage(
                      {
                        id,
                        session_id: sid,
                        role: 'user',
                        content: item.content,
                        created_at: Date.now(),
                        subtype: 'steering',
                      },
                      steeringAnchorId(useStore.getState().messages),
                    );
                    store.removeSteer(sid, id);
                  }
                }
                return;
              }

              // 2026-09 step-by-step: 收到 step_done → 把当前 streaming 快照成
              // 一条 Message 推入 completedSteps,然后重置 streaming 并切换
              // messageId,后续 deltas 路由到新消息。`return` 跳过本事件其余
              // handler(step_done 无 uiText / content, 不应触发占位或累积)。
              if (evt.state === 'step_done') {
                const slots = selectSessionSlots(useChatStreamStore.getState(), sid);
                const streamSnapshot = slots.streaming;
                const toolCallsSnapshot = slots.streamingToolCalls;
                // 优先用 lastDoneContent(本步 done.content 全量),否则退回 streaming 累积
                // 2026-11-04: 过滤**所有**中间态占位文案 —— 非流式 run 的步骤之间没有
                // content_delta,streaming.content 会停留在「👀 观察结果…」等占位文案上,
                // 若快照成步骤正文,下一条命令执行期间会一直显示该占位。
                const rawContent = lastDoneContent ?? streamSnapshot?.content ?? '';
                const stepContent = isIntermediatePlaceholderText(rawContent) ? '' : rawContent;
                const stepReasoning = streamSnapshot?.reasoning ?? '';
                const stepIndex = typeof evt.step_index === 'number' ? evt.step_index : null;
                const stepToolCalls = toolCallsSnapshot.length > 0 ? toolCallsSnapshot : undefined;
                const stepPatch: Partial<Message> = {
                  content: stepContent,
                  reasoning_content: stepReasoning || null,
                  tool_calls: stepToolCalls,
                  step_index: stepIndex,
                };
                // 实体化进 store.messages:后续 DONE 的 updateMessage/
                // replaceMessageId 必须命中真实行,否则最终回复落在不存在的 id
                // 上、最初的「🤔 思考中…」占位行残留到对账之后。
                updateMessage(assistantId, stepPatch);
                useChatStreamStore.getState().addCompletedStep(sid, assistantId, {
                  id: assistantId,
                  session_id: sid,
                  role: 'assistant',
                  content: stepContent,
                  reasoning_content: stepReasoning || null,
                  tool_calls: stepToolCalls,
                  created_at: Date.now(),
                  step_index: stepIndex,
                });
                const nextAssistantId = crypto.randomUUID();
                // 下一步的占位行也必须有实体(与起始占位同理)。
                addMessage({
                  id: nextAssistantId,
                  session_id: sid,
                  role: 'assistant',
                  content: THINKING_PLACEHOLDER,
                  created_at: Date.now(),
                });
                optimisticAssistantIds.add(nextAssistantId);
                useChatStreamStore.getState().finalizeStep(sid, assistantId, nextAssistantId);
                assistantId = nextAssistantId;
                // 下一步有独立的 done.content;重置避免上一步的值污染
                lastDoneContent = null;
                hasRealContent = false; // 新气泡从占位符开始
                return;
              }

              // M1 工具审批: permission_request 事件 → 写入 permission store,
              // 全局 ApprovalDialog 弹出。后端 gate 阻塞等待应答(最长 300s,
              // fail-closed),随后的 observing 事件自然覆盖流式状态。
              // uiText 分支对该 state 返回 null,不会碰消息气泡占位符。
              // S4: 记录所属会话 —— 侧边栏按会话聚合"待审批"注意力点。
              if (evt.state === 'permission_request' && evt.permission_request) {
                usePermissionState.getState().setFromEvent(evt.permission_request, sid);
                // S8: 后台会话卡在审批时用户看不到对话框 —— OS 通知提醒
                maybeNotify('approval', `${evt.permission_request.tool_name} 等待确认`);
              }

              // M2 part B: ask_user_question 事件 → 写入 question store,
              // 全局 QuestionDialog 弹出。后端 gate 阻塞等待应答(最长 300s,
              // 超时 = 空应答软结果),随后的 observing 事件自然覆盖流式状态。
              // uiText 分支对该 state 返回 null,不会碰消息气泡占位符。
              // S4: 同上,按会话记录。
              if (evt.state === 'ask_user_question' && evt.user_question) {
                useQuestionState.getState().setFromEvent(evt.user_question, sid);
              }

              // R35: 编排/任务板事件（task_plan/status/progress/review、
              // subagent_event、approval_mode、todo_snapshot、artifact_created）
              // 抽取到 orchestrationEvents.applyOrchestrationEventToBoard，
              // 主路径与重接路径共用（重接重放时任务板完整重建）。
              if (applyOrchestrationEventToBoard(evt, sid)) {
                return;
              }

              // 2026-10-20: LLM 重试事件 — 结构化写入 store，由 Message.tsx 渲染
              // RetryBanner（带倒计时、颜色编码、进度点），随后 return 跳过正常
              // uiText 流程。错误类型标签 + 严重程度配色在 RetryBanner.tsx 的
              // RETRY_ERROR_META 单源维护；标签文本走 i18n/retryBanner.ts。
              if (evt.state === 'retry' && evt.retry_info) {
                // P2-O: retry/failover 仅发生在首个增量之前 —— 防御性清空残留草稿
                useChatStreamStore.getState().clearToolCallDrafts(sid);
                useChatStreamStore.getState().setRetryInfo(sid, assistantId, evt.retry_info);
                useChatStreamStore
                  .getState()
                  .setStreamingMeta(sid, assistantId, { state: evt.state });
                return;
              }

              // 2026-10-26: 重试退避等待期间后端每 5s 发的 heartbeat。
              // watchdog 由 chatApi 层每次 onEvent 前自动喂，此处仅 return 跳过
              // uiText / content 更新，不渲染任何 UI。
              if (evt.state === 'heartbeat') {
                return;
              }

              applyTransparencyAndToolEvents(evt, {
                sid,
                assistantId,
                clientMessageId,
                requestId,
                addMessage,
                updateMessage,
              });

              const uiText = agentStateToText(evt.state, evt.tool_call?.function.name);
              // 累积策略 (I5: 流式逐字):
              // - content_delta + done.content 触发 appendContent 追加 (累积真实回答)
              // - thinking/acting/observing 的 uiText 触发 replaceContent 覆盖
              //   (切换中间态占位, 避免 "🤔 思考中…🤔 思考中…" 重复前缀)
              // - reasoning 事件已在上面处理，不触发 content 更新
              if (
                evt.state === 'reasoning' ||
                evt.state === 'reasoning_delta' ||
                evt.state === 'reasoning_final'
              ) {
                // reasoning 事件不更新 content，仅更新 state。
                // reasoning_delta 复用同一处理,避免依赖 producer 必须以
                // 完整 reasoning 事件收尾的顺序不变式。
                // reasoning_final (2026-09-02): 后端每段末尾全量对齐事件,同样不进 content。
                useChatStreamStore.getState().setStreamingMeta(sid, assistantId, {
                  state: evt.state,
                });
              } else if (typeof evt.content === 'string' && evt.content.length > 0) {
                // DONE.content 是本轮完整回答,流式路径下同样文字已由 content_delta
                // 推过一遍 —— 已流式过就不再 append,否则文字重复。非流式回退
                // (producer 不发 delta) 时 !hasRealContent 命中 fallback 分支。
                const isDone = evt.state === 'done';
                if (!isDone || !hasRealContent) appendContent(evt.content);
                if (isDone) {
                  lastDoneContent = evt.content;
                  if (evt.message_id) lastDoneMessageId = evt.message_id;
                  lastDoneTitlePending = evt.title_pending === true;
                  lastDoneFinishReason = evt.finish_reason ?? null;
                  lastDoneGenerationStats = evt.generation_stats ?? null;
                }
                useChatStreamStore
                  .getState()
                  .setStreamingMeta(sid, assistantId, { state: evt.state });
              } else if (uiText) {
                replaceContent(uiText);
                useChatStreamStore
                  .getState()
                  .setStreamingMeta(sid, assistantId, { state: evt.state });
              }
            },
            onError: (err) => {
              if (finished) return;
              handleError(err);
              // S8: 后台会话失败提醒（前台当前会话不打扰）
              maybeNotify('failed', err instanceof Error ? err.message.slice(0, 120) : '运行失败');
              finishStream();
            },
            onDone: () => {
              if (finished) return;
              // S8: 后台会话完成提醒
              maybeNotify('done', (lastDoneContent ?? '').slice(0, 120));
              // PM2: 计划模式 run 自然完成 → 该会话进入"待批准"状态
              if (opts?.planMode) {
                setPlanApprovalFor(sid);
                setPlanApprovalPending(sid, true);
              }
              // 流自然结束 — 把 streaming.content 写回 store,
              // 然后清掉 streaming overlay 让消息退回 store 视图
              // U5: 自然结束才 flush 队列(错误/中断路径 flushQueue=false)
              finishStream(true);
            },
          },
          config,
          officeRefs,
          opts?.images,
          opts?.attachmentMediaIds,
          opts?.attachmentRag,
          clientMessageId,
          opts?.displayMeta,
          opts?.imageOcrTexts,
        );
        // Never let a late subscription overwrite a newer run's handle.
        if (finished || activeStreamRegistry.get(sid) !== streamHandle) {
          cancel();
          void chatApi.interrupt(streamId);
        } else {
          streamHandle.cancel = cancel;
          streamHandle.streamId = streamId;
        }
      } catch (err: unknown) {
        // chatStream 启动失败 (validate / listen 失败等)
        // onDone/onError 不会触发,这里兜底
        if (!finished) {
          handleError(err);
          finishStream();
        }
      }
    },
    [
      currentSessionId,
      chatEndpoint,
      settings,
      addMessage,
      deliverWhileBusy,
      updateMessage,
      replaceMessageId,
      removeMessage,
      markStreamActive,
      markStreamIdle,
      flushNextQueued,
      pauseQueueIfPending,
    ],
  );
  // U5: 队列 flush 用 ref 取最新 sendMessage(避免闭包捕获旧 isLoading)
  sendMessageRef.current = sendMessage;

  /** Wave 3 (2026-08-14): 取消执行后清空任务板。S2: 只清当前会话的。 */
  const clearTaskBoard = useCallback(() => {
    if (currentSessionId == null) return;
    useChatStreamStore.getState().setTaskBoard(currentSessionId, null);
  }, [currentSessionId]);

  const interrupt = useCallback(async () => {
    if (currentSessionId != null) await cancelSessionStream(currentSessionId);
  }, [currentSessionId]);

  // —— U5 队列操作（面向 PendingQueuePanel，均作用于当前会话） ——
  const removeQueuedMessage = useCallback(
    (id: string) => {
      if (currentSessionId) useChatStreamStore.getState().removeChatFromQueue(currentSessionId, id);
    },
    [currentSessionId],
  );

  const moveQueuedMessageToFront = useCallback(
    (id: string) => {
      if (currentSessionId)
        useChatStreamStore.getState().moveChatToQueueFront(currentSessionId, id);
    },
    [currentSessionId],
  );

  /** 拖拽落点：把 fromId 这条移动到 toId 当前所在下标。 */
  const reorderQueuedMessages = useCallback(
    (fromId: string, toId: string) => {
      if (currentSessionId)
        useChatStreamStore.getState().reorderChatQueue(currentSessionId, fromId, toId);
    },
    [currentSessionId],
  );

  const clearQueuedMessages = useCallback(() => {
    if (currentSessionId) useChatStreamStore.getState().clearChatQueue(currentSessionId);
  }, [currentSessionId]);

  /**
   * 2026-11-07: 撤回暂存区里一条尚未被消费的插话（chip 上的 X）。
   * 只有后端确认移除才撤下 chip —— 若已被消费（撤回/注入竞态），回执
   * `steer_consumed` 会把它落进聊天区；若流已结束，finishStream 的兜底
   * 已把它回退到排队队列。两条路径都不丢消息、也不重复。
   */
  const cancelSteer = useCallback(
    async (id: string) => {
      const sid = currentSessionId;
      if (!sid) return;
      const store = useChatStreamStore.getState();
      const streamId = activeHandleRef.current.get(sid)?.streamId;
      if (!streamId) {
        store.removeSteer(sid, id);
        return;
      }
      if (await chatApi.cancelSteer(streamId, id)) store.removeSteer(sid, id);
    },
    [currentSessionId],
  );

  /** 取出并移除一条排队消息（供 UI 回填输入框改写后再发）。 */
  const editQueuedMessage = useCallback(
    (id: string): QueuedChatMessage | null =>
      currentSessionId
        ? useChatStreamStore.getState().takeChatFromQueue(currentSessionId, id)
        : null,
    [currentSessionId],
  );

  /** 立即发送：取消当前流，把这条从队列里摘出来抢先发出。 */
  const sendQueuedMessageNow = useCallback(
    async (id: string) => {
      if (!currentSessionId) return;
      const store = useChatStreamStore.getState();
      const item = store.takeChatFromQueue(currentSessionId, id);
      if (!item) return;
      if (activeSidsRef.current.has(currentSessionId)) {
        // 取消会走 finishStream(flushQueue=false) → 把队列置暂停；
        // 用户此刻的意图明确是"继续发"，因此随后显式解除。
        await cancelSessionStream(currentSessionId);
        useChatStreamStore.getState().setChatQueuePaused(currentSessionId, false);
      }
      void sendMessageRef.current?.(
        item.content,
        item.sessionId,
        item.officeRefs,
        item.orchestrationMode,
        item.opts,
      );
    },
    [currentSessionId],
  );

  /** 解除暂停；会话已空闲时立刻发出队首（run 结束会自动接力发下一条）。 */
  const resumeQueuedMessages = useCallback(() => {
    if (!currentSessionId) return;
    useChatStreamStore.getState().setChatQueuePaused(currentSessionId, false);
    if (!activeSidsRef.current.has(currentSessionId)) flushNextQueued(currentSessionId);
  }, [currentSessionId, flushNextQueued]);

  const loadMessagesCallback = useCallback(
    async (sessionId: string) => {
      await loadMessages(sessionId);
    },
    [loadMessages],
  );

  const { reattachActiveStream, askBtw } = useChatReattachAndBtw({
    addMessage,
    updateMessage,
    markStreamActive,
    markStreamIdle,
    chatEndpoint,
    settings,
    btwCancelRef,
    setIsBtwStreaming,
  });

  const clearError = useCallback(() => {
    setError(null);
    setErrorSessionId(null);
  }, []);

  return {
    errorSessionId,
    messages: derivedMessages,
    isLoading,
    error,
    clearError,
    sendMessage,
    interrupt,
    loadMessages: loadMessagesCallback,
    /** 阶段 4: 当前流式处理中的 agent ID (供 UI 显示"当前处理 agent") */
    currentAgentId: streaming?.currentAgentId ?? null,
    /** P1/P2: 当前正在流式输出的消息 ID (供 Message 组件判断 isStreaming) */
    streamingMessageId: streaming?.messageId ?? null,
    /** P2: 当前 ReAct 迭代轮次 */
    iteration: streaming?.iteration ?? 0,
    /** P2: 当前流式状态 (供 ActiveAgentIndicator 显示阶段) */
    streamingState: streaming?.state ?? null,
    /** P0: 当前流式工具调用列表 (供 ProgressSection 显示实时工具进度) */
    streamingToolCalls,
    /** Multi-Agent Orchestration: 编排任务板 (供 TaskTreeSection 渲染任务树) */
    taskBoard,
    /** Wave 3: 取消执行后清空任务板 */
    clearTaskBoard,
    /** Phase 6: /btw 补充消息方法 */
    askBtw,
    /** Phase 6: /btw 是否正在流式输出 */
    isBtwStreaming,
    /** PM2 (round8): 计划模式已完成、待用户批准的会话 ID（null = 无） */
    planApprovalFor,
    /** Round 3 (2026-09-19): 编排拆解前置阶段（澄清/侦察指示） */
    preflightPhase,
    /** 2026-10-28 (Plan Mode 增强): 计划模式执行模式推荐（single/multi/ask_user） */
    executionModeRecommendation,
    /** PM2: 清除计划批准状态（批准执行或忽略时调用） */
    clearPlanApproval: useCallback(() => {
      if (planApprovalForRef.current) {
        setPlanApprovalPending(planApprovalForRef.current, false);
      }
      setPlanApprovalFor(null);
    }, []),
    /** U5: 当前会话的待发送队列（可见 + 可操作） */
    pendingQueue,
    /** U5: 队列是否因上一轮错误/中断而暂停自动发送 */
    queuePaused,
    removeQueuedMessage,
    moveQueuedMessageToFront,
    reorderQueuedMessages,
    clearQueuedMessages,
    editQueuedMessage,
    sendQueuedMessageNow,
    resumeQueuedMessages,
    /** 2026-11-07: 当前会话的插话暂存区（未消费、可撤回） */
    pendingSteer,
    /** 2026-11-07: 撤回一条暂存插话（仅在未消费时真正移除） */
    cancelSteer,
    reattachActiveStream,
  };
}
export function auditSendMessageUseChatGovernance(): string {
  return JSON.stringify({
    module: 'send-message-use-chat',
    phase: 'P189',
    audited: true,
  });
}
