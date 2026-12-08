import type {
  Task,
  TaskCreateResponse,
  TaskGenerateRequest,
  TaskGenerationJob,
  TaskUpdate,
} from '@/types/task.d.ts'
import { http } from '@/lib/http'

export async function getAllTasks(): Promise<Task[]> {
  return await http('/api/tasks')
}

export async function createTaskWithAI(data: TaskGenerateRequest): Promise<TaskCreateResponse> {
  return await http('/api/tasks/generate', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(data),
  })
}

export async function getTaskGenerationJob(jobId: string): Promise<TaskGenerationJob> {
  const result = await http(`/api/tasks/generate-jobs/${jobId}`)
  return result.job
}

export async function updateTask(taskId: number, data: TaskUpdate): Promise<Task> {
  const result = await http(`/api/tasks/${taskId}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(data),
  })
  return result.task
}

export async function startTask(taskId: number): Promise<void> {
  await http(`/api/tasks/start/${taskId}`, { method: 'POST' })
}

export async function stopTask(taskId: number): Promise<void> {
  await http(`/api/tasks/stop/${taskId}`, { method: 'POST' })
}

export async function deleteTask(taskId: number): Promise<void> {
  await http(`/api/tasks/${taskId}`, { method: 'DELETE' })
}

// ---------------------------------------------------------------------------
// 批量操作
// ---------------------------------------------------------------------------
export interface BatchStartResult {
  message: string;
  started: string[];
  skipped: Array<{ id: number; name: string; reason: string }>;
  total_candidates: number;
}

export async function batchStartTasks(taskIds: number[] = [], limit = 3): Promise<BatchStartResult> {
  return await http('/api/tasks/batch/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_ids: taskIds, limit, enabled_only: false }),
  })
}

export async function batchStopTasks(taskIds: number[] = []): Promise<{ message: string; stopped: string[] }> {
  return await http('/api/tasks/batch/stop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_ids: taskIds }),
  })
}

export async function batchToggleTasks(taskIds: number[], enabled: boolean): Promise<{ message: string; changed: number }> {
  return await http('/api/tasks/batch/toggle', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_ids: taskIds, enabled }),
  })
}

export async function batchDeleteTasks(taskIds: number[]): Promise<{ message: string; deleted: string[]; skipped: Array<{ id: number; name: string; reason: string }> }> {
  return await http('/api/tasks/batch/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_ids: taskIds }),
  })
}
