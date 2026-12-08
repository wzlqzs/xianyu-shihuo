"""
任务管理路由
"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import List
import os
import aiofiles
from src.api.dependencies import (
    get_process_service,
    get_scheduler_service,
    get_task_generation_service,
    get_task_service,
)
from src.services.task_service import TaskService
from src.services.process_service import ProcessService
from src.services.scheduler_service import SchedulerService
from src.services.task_generation_service import TaskGenerationService
from src.services.task_generation_runner import (
    build_task_create,
    run_ai_generation_job,
)
from src.services.task_payloads import serialize_task, serialize_tasks
from src.domain.models.task import TaskCreate, TaskUpdate, TaskGenerateRequest
from src.prompt_utils import generate_criteria
from src.utils import resolve_task_log_path
from src.services.account_strategy_service import normalize_account_strategy
from src.infrastructure.persistence.storage_names import build_result_filename
from src.services.price_history_service import delete_price_snapshots
from src.services.result_storage_service import delete_result_file_records
router = APIRouter(prefix="/api/tasks", tags=["tasks"])

async def _reload_scheduler_if_needed(
    task_service: TaskService,
    scheduler_service: SchedulerService,
):
    tasks = await task_service.get_all_tasks()
    await scheduler_service.reload_jobs(tasks)


def _has_keyword_rules(rules) -> bool:
    return bool(rules and len(rules) > 0)


def _validate_final_account_strategy(existing_task, task_update: TaskUpdate) -> None:
    account_state_file = (
        task_update.account_state_file
        if task_update.account_state_file is not None
        else existing_task.account_state_file
    )
    account_strategy = normalize_account_strategy(
        task_update.account_strategy,
        account_state_file,
    )
    task_update.account_strategy = account_strategy
    if account_strategy == "fixed" and not account_state_file:
        raise HTTPException(status_code=400, detail="固定账号模式下必须选择账号。")
@router.get("", response_model=List[dict])
async def get_tasks(
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """获取所有任务"""
    tasks = await service.get_all_tasks()
    return serialize_tasks(tasks, scheduler_service)
@router.get("/{task_id}", response_model=dict)
async def get_task(
    task_id: int,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """获取单个任务"""
    task = await service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")
    return serialize_task(task, scheduler_service)
@router.post("/", response_model=dict)
async def create_task(
    task_create: TaskCreate,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """创建新任务"""
    task = await service.create_task(task_create)
    await _reload_scheduler_if_needed(service, scheduler_service)
    return {"message": "任务创建成功", "task": serialize_task(task, scheduler_service)}
@router.post("/generate", response_model=dict)
async def generate_task(
    req: TaskGenerateRequest,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
    generation_service: TaskGenerationService = Depends(get_task_generation_service),
):
    """创建任务。AI模式会生成分析标准，关键词模式直接保存规则。"""
    print(f"收到任务生成请求: {req.task_name}，模式: {req.decision_mode}")

    try:
        mode = req.decision_mode or "ai"
        if mode == "ai":
            job = await generation_service.create_job(req.task_name)
            generation_service.track(
                run_ai_generation_job(
                    job_id=job.job_id,
                    req=req,
                    task_service=service,
                    scheduler_service=scheduler_service,
                    generation_service=generation_service,
                )
            )
            return JSONResponse(
                status_code=202,
                content={
                    "message": "AI 任务生成已开始。",
                    "job": job.model_dump(mode="json"),
                },
            )

        task = await service.create_task(build_task_create(req, ""))
        await _reload_scheduler_if_needed(service, scheduler_service)
        return {"message": "任务创建成功。", "task": serialize_task(task, scheduler_service)}

    except HTTPException:
        raise
    except Exception as e:
        error_msg = f"AI任务生成API发生未知错误: {str(e)}"
        print(error_msg)
        import traceback
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=error_msg)
@router.get("/generate-jobs/{job_id}", response_model=dict)
async def get_task_generation_job(
    job_id: str,
    generation_service: TaskGenerationService = Depends(get_task_generation_service),
):
    """获取任务生成作业状态"""
    job = await generation_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务生成作业未找到")
    return {"job": job.model_dump(mode="json")}
@router.patch("/{task_id}", response_model=dict)
async def update_task(
    task_id: int,
    task_update: TaskUpdate,
    service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """更新任务"""
    try:
        existing_task = await service.get_task(task_id)
        if not existing_task:
            raise HTTPException(status_code=404, detail="任务未找到")
        _validate_final_account_strategy(existing_task, task_update)

        current_mode = getattr(existing_task, "decision_mode", "ai") or "ai"
        target_mode = task_update.decision_mode or current_mode
        description_changed = (
            task_update.description is not None
            and task_update.description != existing_task.description
        )
        switched_to_ai = current_mode != "ai" and target_mode == "ai"

        if target_mode == "keyword":
            final_rules = (
                task_update.keyword_rules
                if task_update.keyword_rules is not None
                else getattr(existing_task, "keyword_rules", [])
            )
            if not _has_keyword_rules(final_rules):
                raise HTTPException(status_code=400, detail="关键词模式下至少需要一个关键词。")
        if target_mode == "ai" and (description_changed or switched_to_ai):
            print(f"检测到任务 {task_id} 需要刷新 AI 标准文件，开始重新生成...")
            try:
                description_for_ai = (
                    task_update.description
                    if task_update.description is not None
                    else existing_task.description
                )
                if not str(description_for_ai or "").strip():
                    raise HTTPException(status_code=400, detail="AI 模式下详细需求不能为空。")
                safe_keyword = "".join(
                    c for c in existing_task.keyword.lower().replace(' ', '_')
                    if c.isalnum() or c in "_-"
                ).rstrip()
                output_filename = f"prompts/{safe_keyword}_criteria.txt"
                print(f"目标文件路径: {output_filename}")
                print("开始调用 AI 生成新的分析标准...")
                generated_criteria = await generate_criteria(
                    user_description=description_for_ai,
                    reference_file_path="prompts/macbook_criteria.txt"
                )
                if not generated_criteria or len(generated_criteria.strip()) == 0:
                    print("AI 返回的内容为空")
                    raise HTTPException(status_code=500, detail="AI 未能生成分析标准，返回内容为空。")
                print(f"保存新的分析标准到: {output_filename}")
                os.makedirs("prompts", exist_ok=True)
                async with aiofiles.open(output_filename, 'w', encoding='utf-8') as f:
                    await f.write(generated_criteria)
                print(f"新的分析标准已保存")
                task_update.ai_prompt_criteria_file = output_filename
                print(f"已更新 ai_prompt_criteria_file 字段为: {output_filename}")
            except HTTPException:
                raise
            except Exception as e:
                error_msg = f"重新生成 criteria 文件时出错: {str(e)}"
                print(error_msg)
                import traceback
                print(traceback.format_exc())
                raise HTTPException(status_code=500, detail=error_msg)
        task = await service.update_task(task_id, task_update)
        await _reload_scheduler_if_needed(service, scheduler_service)
        return {"message": "任务更新成功", "task": serialize_task(task, scheduler_service)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
@router.delete("/{task_id}", response_model=dict)
async def delete_task(
    task_id: int,
    service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """删除任务"""
    task = await service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")

    await process_service.stop_task(task_id)
    success = await service.delete_task(task_id)
    if not success:
        raise HTTPException(status_code=404, detail="任务未找到")
    await _reload_scheduler_if_needed(service, scheduler_service)
    try:
        keyword = (task.keyword or "").strip()
        if keyword:
            remaining_tasks = await service.get_all_tasks()
            keyword_still_in_use = any(
                (remaining_task.keyword or "").strip() == keyword
                for remaining_task in remaining_tasks
            )
            if not keyword_still_in_use:
                await delete_result_file_records(build_result_filename(keyword))
                delete_price_snapshots(keyword)
    except Exception as e:
        print(f"删除任务结果文件时出错: {e}")

    try:
        log_file_path = resolve_task_log_path(task_id, task.task_name)
        if os.path.exists(log_file_path):
            os.remove(log_file_path)
    except Exception as e:
        print(f"删除任务日志文件时出错: {e}")
    return {"message": "任务删除成功"}
@router.post("/start/{task_id}", response_model=dict)
async def start_task(
    task_id: int,
    task_service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
):
    """启动单个任务"""
    task = await task_service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")
    if not task.enabled:
        raise HTTPException(status_code=400, detail="任务已被禁用，无法启动")
    if task.is_running:
        raise HTTPException(status_code=400, detail="任务已在运行中")
    success = await process_service.start_task(task_id, task.task_name)
    if not success:
        raise HTTPException(status_code=500, detail="启动任务失败")
    return {"message": f"任务 '{task.task_name}' 已启动"}
@router.post("/stop/{task_id}", response_model=dict)
async def stop_task(
    task_id: int,
    task_service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
):
    """停止单个任务"""
    task = await task_service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")
    await process_service.stop_task(task_id)
    return {"message": f"任务ID {task_id} 已发送停止信号"}


# ---------------------------------------------------------------------------
# 批量操作（用户需求：全选/反选/批量删除/批量启动）
# ---------------------------------------------------------------------------
class BatchTaskRequest(BaseModel):
    task_ids: list[int]


class BatchStartRequest(BaseModel):
    task_ids: list[int] = []
    # 留空 = 全部任务；true = 只跑启用的
    enabled_only: bool = False
    # 一次最多启动几个（防止一口气跑 27 个被风控）
    limit: int = 0


@router.post("/batch/start", response_model=dict)
async def batch_start_tasks(
    payload: BatchStartRequest,
    task_service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
):
    """批量启动任务。

    为什么要 limit：一次启动 27 个任务会同时开 27 个爬虫进程，
    瞬间把闲鱼的搜索接口打满，直接触发风控。默认一次最多 3 个。
    """
    all_tasks = await task_service.get_all_tasks()

    if payload.task_ids:
        targets = [t for t in all_tasks if t.id in set(payload.task_ids)]
    elif payload.enabled_only:
        targets = [t for t in all_tasks if t.enabled]
    else:
        targets = list(all_tasks)

    # ⚠️ 必须先过滤再截断。
    #
    # 原来的写法是先 targets[:cap] 再逐个检查 enabled/is_running。
    # 后果：任务列表前 3 个恰好是禁用的，点「批量启动」会显示
    # 「已启动 0 个」—— 明明后面有可用任务却一个都不启动，用户完全无法理解。
    # 现在先把不可用的剔掉，再从剩下的里面取 cap 个。
    eligible = [t for t in targets if t.enabled and not t.is_running]
    ineligible = [t for t in targets if not t.enabled or t.is_running]

    # 默认一次最多 3 个，避免并发过高
    cap = payload.limit if payload.limit > 0 else 3
    to_start = eligible[:cap]
    # 超出配额的不算失败，只是这轮没轮到
    overflow = eligible[cap:]

    started: list[str] = []
    skipped: list[dict] = []

    for task in ineligible:
        reason = "任务未启用" if not task.enabled else "已在运行"
        skipped.append({"id": task.id, "name": task.task_name, "reason": reason})

    for task in overflow:
        skipped.append(
            {"id": task.id, "name": task.task_name, "reason": f"超出本轮配额（每次最多 {cap} 个）"}
        )

    for task in to_start:
        ok = await process_service.start_task(task.id, task.task_name)
        if ok:
            started.append(task.task_name)
        else:
            skipped.append(
                {"id": task.id, "name": task.task_name, "reason": "启动失败（可能被失败保护暂停）"}
            )

    return {
        "message": f"已启动 {len(started)} 个任务",
        "started": started,
        "skipped": skipped,
        "total_candidates": len(targets),
    }


@router.post("/batch/stop", response_model=dict)
async def batch_stop_tasks(
    payload: BatchTaskRequest,
    task_service: TaskService = Depends(get_task_service),
    process_service: ProcessService = Depends(get_process_service),
):
    """批量停止任务。"""
    all_tasks = await task_service.get_all_tasks()
    targets = (
        [t for t in all_tasks if t.id in set(payload.task_ids)]
        if payload.task_ids
        else [t for t in all_tasks if t.is_running]
    )

    stopped: list[str] = []
    for task in targets:
        if await process_service.stop_task(task.id):
            stopped.append(task.task_name)

    return {"message": f"已停止 {len(stopped)} 个任务", "stopped": stopped}


@router.post("/batch/toggle", response_model=dict)
async def batch_toggle_tasks(
    payload: dict,
    task_service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """批量启用/禁用。payload: {task_ids: [...], enabled: true/false}

    task_ids 为空时对全部任务生效。
    """
    task_ids = payload.get("task_ids") or []
    enabled = bool(payload.get("enabled", True))

    all_tasks = await task_service.get_all_tasks()
    targets = (
        [t for t in all_tasks if t.id in set(task_ids)]
        if task_ids
        else list(all_tasks)
    )

    changed = 0
    for task in targets:
        if task.enabled == enabled:
            continue
        try:
            # 这里用 update_task 改 enabled 字段，走的是和单条编辑相同的路径，
            # 不会碰运行状态（is_running 由进程服务维护）。
            await task_service.update_task(task.id, TaskUpdate(enabled=enabled))
            changed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"批量切换 {task.task_name} 失败: {exc}")

    # 必须重载调度器：否则已禁用的任务仍会按 cron 被拉起。
    await _reload_scheduler_if_needed(task_service, scheduler_service)

    state = "启用" if enabled else "禁用"
    return {"message": f"已{state} {changed} 个任务", "changed": changed}


@router.post("/batch/delete", response_model=dict)
async def batch_delete_tasks(
    payload: BatchTaskRequest,
    task_service: TaskService = Depends(get_task_service),
    scheduler_service: SchedulerService = Depends(get_scheduler_service),
):
    """批量删除任务。运行中的不允许删，避免进程变孤儿。"""
    all_tasks = await task_service.get_all_tasks()
    targets = [t for t in all_tasks if t.id in set(payload.task_ids)]

    deleted: list[str] = []
    skipped: list[dict] = []
    for task in targets:
        if task.is_running:
            skipped.append({"id": task.id, "name": task.task_name, "reason": "正在运行，先停止"})
            continue
        try:
            await task_service.delete_task(task.id)
            deleted.append(task.task_name)
        except Exception as exc:  # noqa: BLE001
            skipped.append({"id": task.id, "name": task.task_name, "reason": str(exc)})

    # 必须重载调度器：否则已删除的任务仍会到点被拉起（然后因找不到配置
    # 而用默认值跑，等于「删除的任务复活并跑错配置」）。
    await _reload_scheduler_if_needed(task_service, scheduler_service)

    return {
        "message": f"已删除 {len(deleted)} 个任务",
        "deleted": deleted,
        "skipped": skipped,
    }
