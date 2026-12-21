"""Deep Research 流程。

实现多步骤研究：网络搜索 → 收集来源 → LLM 综合 → 自动 Ingest。
"""
import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .files import secure_delete_path, secure_write_temp_file
from .ingest import IngestConfig, ingest_source
from .web_search import SearchProvider, WebSearchResult, multi_query_search

logger = logging.getLogger(__name__)

RESEARCH_ERROR_CODE = "deep_research_failed"
RESEARCH_ERROR_MESSAGE = "Deep Research 失败"
RESEARCH_SYNTHESIS_ERROR_MESSAGE = "研究综合失败"


@dataclass
class ResearchTask:
    """研究任务。"""

    id: str
    topic: str
    status: str = "queued"  # queued, searching, synthesizing, done, error
    queries: List[str] = field(default_factory=list)
    web_results: List[WebSearchResult] = field(default_factory=list)
    synthesis: str = ""
    saved_path: str = ""
    error: Optional[Dict[str, str]] = None


async def _generate_base_queries(topic: str, llm_call: Callable) -> List[str]:
    """基础查询生成（3-5 条；LLM 失败回落 [topic]）。"""
    prompt = f"""你是一个研究助手。针对以下研究主题，生成 3-5 个不同的搜索查询，以获取全面的信息。

研究主题: {topic}

要求:
1. 每个查询应该从不同角度探索主题
2. 查询应该具体且有针对性
3. 使用英文或中文（根据主题语言）
4. 输出 JSON 数组格式

输出格式:
["query 1", "query 2", "query 3"]

只输出 JSON 数组，不要其他内容。"""

    messages = [{"role": "user", "content": prompt}]

    try:
        response = await llm_call(messages, temperature=0.7)

        # 解析 JSON
        response = response.strip()
        if response.startswith("```json"):
            response = response[7:-3].strip()
        elif response.startswith("```"):
            response = response[3:-3].strip()

        queries = json.loads(response)

        if not isinstance(queries, list):
            raise ValueError("LLM 返回的不是数组")

        return [str(q) for q in queries[:5]]  # 最多 5 个查询

    except Exception as e:
        logger.error("generate_search_queries failed: error_type=%s", type(e).__name__)
        # 回退：使用主题作为查询
        return [topic]


async def generate_search_queries(
    topic: str, llm_call: Callable, *, perspectives: bool = False
) -> List[str]:
    """使用 LLM 生成多个搜索查询。

    Args:
        topic: 研究主题
        llm_call: LLM 调用函数
        perspectives: P2-3 STORM 视角增强（默认关闭）——追加多视角 persona
            查询；增强失败宽容回落到基础查询，不影响既有行为。

    Returns:
        List[str]: 生成的搜索查询列表
    """
    base = await _generate_base_queries(topic, llm_call)
    if not perspectives:
        return base
    try:
        from backend.literature.perspective import (
            build_persona_prompt,
            build_persona_queries,
            parse_personas,
        )

        raw = await llm_call(build_persona_prompt(topic), temperature=0.7)
        personas = parse_personas(str(raw or ""))
        extra = await build_persona_queries(topic, personas, llm_call)
    except Exception as e:  # noqa: BLE001 — 视角增强失败不阻塞检索
        logger.warning("perspective query expansion failed: %s", type(e).__name__)
        extra = ()
    return list(dict.fromkeys([*base, *extra]))[:8]


async def synthesize_research(
    topic: str,
    web_results: List[WebSearchResult],
    llm_call: Callable,
) -> str:
    """使用 LLM 综合搜索结果。

    Args:
        topic: 研究主题
        web_results: 网络搜索结果
        llm_call: LLM 调用函数

    Returns:
        str: 综合报告（Markdown 格式）
    """
    # 构建来源摘要
    sources_text = []
    for i, result in enumerate(web_results[:10], 1):  # 最多 10 个来源
        sources_text.append(
            f"[{i}] {result.title}\n    URL: {result.url}\n    摘要: {result.snippet}"
        )

    sources_str = "\n\n".join(sources_text)

    prompt = f"""你是一个研究助手。基于以下网络搜索结果，为研究主题撰写一份综合报告。

研究主题: {topic}

网络搜索结果:
{sources_str}

要求:
1. 撰写一份结构化的 Markdown 报告
2. 包含以下部分:
   - 概述（2-3 段）
   - 关键发现（使用列表）
   - 详细分析（分小节）
   - 结论
3. 在适当位置引用来源（使用 [1], [2] 等标记）
4. 在报告末尾列出所有引用的来源
5. 使用中文撰写（除非主题是其他语言）
6. 确保内容准确，不要编造信息

输出格式: Markdown"""

    messages = [{"role": "user", "content": prompt}]

    try:
        return await llm_call(messages, temperature=0.3)

    except Exception as e:
        logger.error("synthesize_research failed: error_type=%s", type(e).__name__)
        return f"# {RESEARCH_SYNTHESIS_ERROR_MESSAGE}\n\n主题: {topic}\n"


async def deep_research(
    task: ResearchTask,
    project_root: Path,
    search_provider: SearchProvider,
    search_api_key: str = "",
    search_base_url: str = "",
    llm_call: Callable = None,
    ingest_config: IngestConfig = None,
    auto_ingest: bool = True,
    http_post: Optional[Callable] = None,
    progress: Optional[Callable[..., Any]] = None,
    on_checkpoint: Optional[Callable[..., Any]] = None,
) -> ResearchTask:
    """执行 Deep Research 流程。

    Args:
        task: 研究任务
        project_root: 项目根目录
        search_provider: 搜索提供者
        search_api_key: 搜索 API 密钥
        search_base_url: 搜索基础 URL
        llm_call: LLM 调用函数
        ingest_config: Ingest 配置（用于自动 Ingest）
        auto_ingest: 是否自动 Ingest 综合报告

    Returns:
        ResearchTask: 更新后的研究任务
    """
    async def _notify(text: str) -> None:
        if progress is not None:
            await progress({"text": text})

    async def _checkpoint() -> None:
        """阶段完成回调（P2-5 断点续跑）—— 失败只记 debug，绝不阻塞调研。"""
        if on_checkpoint is None:
            return
        try:
            result = on_checkpoint(task)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:  # noqa: BLE001 — 检查点增强不阻塞
            logger.debug("deep_research checkpoint failed: %s", exc)

    if llm_call is None:
        task.status = "error"
        task.error = {"code": RESEARCH_ERROR_CODE, "message": "LLM 配置缺失"}
        return task

    try:
        # P2-5（2026-12-12）：断点续跑 —— task 上已有阶段产物则跳过对应阶段。
        # Step 1: 生成搜索查询
        if task.queries:
            await _notify(f"沿用断点检索词（{len(task.queries)} 个）")
        else:
            task.status = "searching"
            await _notify("生成检索词…")
            logger.info(f"开始研究: {task.topic}")
            task.queries = await generate_search_queries(task.topic, llm_call)
            await _notify(f"生成 {len(task.queries)} 个检索词")
            logger.info(f"生成了 {len(task.queries)} 个搜索查询")
            await _checkpoint()

        # Step 2: 执行网络搜索
        if task.web_results:
            await _notify(f"沿用断点搜索结果（{len(task.web_results)} 条）")
        else:
            await _notify("执行网络搜索…")
            task.web_results = await multi_query_search(
                queries=task.queries,
                provider=search_provider,
                api_key=search_api_key,
                base_url=search_base_url,
                max_results_per_query=5,
            )
            await _notify(f"收集到 {len(task.web_results)} 条搜索结果")
            logger.info(f"收集到 {len(task.web_results)} 个搜索结果")
            await _checkpoint()

        if not task.web_results:
            task.status = "error"
            task.error = {"code": RESEARCH_ERROR_CODE, "message": "未找到相关搜索结果"}
            return task

        # Step 3: LLM 综合（已有综合产物 → 跳过，直接进入 ingest）。
        if task.synthesis:
            await _notify("沿用断点综合结果")
        else:
            task.status = "synthesizing"
            await _notify("综合调研结果…")
            task.synthesis = await synthesize_research(
                task.topic, task.web_results, llm_call
            )
            await _notify("调研综合完成")
            logger.info("研究综合完成")
            await _checkpoint()

        # Step 4: 自动 Ingest（可选；已有 saved_path → 断点已写入知识库，跳过）。
        if auto_ingest and ingest_config is not None:
            if task.saved_path:
                await _notify("沿用断点知识库写入")
            else:
                task.status = "ingesting"
                await _notify("写入知识库…")

                if not callable(http_post):
                    task.status = "error"
                    task.error = {
                        "code": "deep_research_ingest_failed",
                        "message": "自动 Ingest 失败",
                    }
                    return task

                # 将综合报告保存为随机、私有临时文件
                temp_file = secure_write_temp_file(
                    project_root,
                    project_root / ".llm-wiki",
                    ".md",
                    task.synthesis,
                )

                try:
                    # 执行 Ingest
                    result = await ingest_source(
                        config=ingest_config,
                        project_root=project_root,
                        source_file_path=temp_file,
                        llm_call=llm_call,
                        http_post=http_post,
                        logical_filename=f"research_{task.id}.md",
                    )

                    task.saved_path = result.wiki_page_path
                    logger.info(f"研究结果已保存到: {result.wiki_page_path}")
                    await _checkpoint()

                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error("deep_research auto ingest failed: error_type=%s", type(e).__name__)
                    task.status = "error"
                    task.error = {
                        "code": "deep_research_ingest_failed",
                        "message": "自动 Ingest 失败",
                    }
                    return task
                finally:
                    # Cancellation/BaseException must not leave the report behind.
                    with suppress(BaseException):
                        secure_delete_path(project_root, temp_file)

        task.status = "done"
        logger.info(f"研究完成: {task.topic}")

    except Exception as e:
        logger.error("deep_research failed: error_type=%s", type(e).__name__)
        task.status = "error"
        task.error = {"code": RESEARCH_ERROR_CODE, "message": RESEARCH_ERROR_MESSAGE}

    return task
