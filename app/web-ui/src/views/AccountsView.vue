<script setup lang="ts">
/**
 * 登录状态页
 *
 * 说明：这个项目用 CDP 接管真实 Chrome，登录态在浏览器里，
 * 不存在 state/*.json 这种文件。所以原来那个「粘贴 Cookie 的账号管理」
 * 在这里是空的、也没法用，已改成直接显示浏览器里的真实登录状态。
 */
import { onMounted, onUnmounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { toast } from '@/components/ui/toast'
import { getLoginStatus, type LoginStatus } from '@/api/accounts'
import { CheckCircle2, RefreshCcw, AlertTriangle, Chrome } from 'lucide-vue-next'

const status = ref<LoginStatus | null>(null)
const isLoading = ref(false)
let timer: number | null = null

function fmtRemain(sec: number | null | undefined): string {
  if (sec === null || sec === undefined) return '会话期（关浏览器才失效）'
  if (sec <= 0) return '已过期'
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  return h > 0 ? `${h} 小时 ${m} 分` : `${m} 分钟`
}

async function load() {
  isLoading.value = true
  try {
    status.value = await getLoginStatus()
  } catch (e: any) {
    toast({ description: e?.message || '读取登录状态失败' })
  } finally {
    isLoading.value = false
  }
}

// 只在页面可见时轮询。
// 原因：窗口最小化后如果还在定时刷新 → Vue 响应式更新 → DOM 重绘 →
// Edge 认为这个标签页「还有活跃内容」，于是拒绝保持最小化状态
// （表现为点最小化后自己弹回来）。这是实测确认的根因。
function startPolling() {
  stopPolling()
  timer = window.setInterval(() => {
    if (document.visibilityState === 'visible') load()
  }, 10000)
}
function stopPolling() {
  if (timer !== null) {
    window.clearInterval(timer)
    timer = null
  }
}

onMounted(() => {
  load()
  startPolling()
  document.addEventListener('visibilitychange', onVisibility)
})

function onVisibility() {
  if (document.visibilityState === 'visible') {
    load()
    startPolling()
  } else {
    stopPolling()
  }
}

onUnmounted(() => {
  stopPolling()
  document.removeEventListener('visibilitychange', onVisibility)
})
</script>

<template>
  <div class="space-y-6 animate-fade-in">
    <div>
      <h1 class="text-2xl font-black text-slate-800">登录状态</h1>
      <p class="mt-1 text-sm text-slate-500">
        这个工具通过 CDP 接管你的真实 Chrome，登录态在浏览器里，不需要在这里粘贴 Cookie。
      </p>
    </div>

    <Card v-if="status">
      <CardHeader>
        <div class="flex items-center justify-between">
          <div>
            <CardTitle class="flex items-center gap-2">
              <Chrome class="h-5 w-5 text-slate-600" />
              调试浏览器
            </CardTitle>
            <CardDescription>{{ status.browser || 'Chrome' }} · {{ status.cdp_url || '—' }}</CardDescription>
          </div>
          <Badge
            :variant="status.reachable ? 'default' : 'destructive'"
            :class="status.reachable ? 'bg-emerald-500' : ''"
          >
            {{ status.reachable ? '已连接' : '连不上' }}
          </Badge>
        </div>
      </CardHeader>

      <CardContent class="space-y-5">
        <!-- 登录态结论 -->
        <div
          class="flex items-start gap-3 rounded-xl p-4"
          :class="status.logged_in ? 'bg-emerald-50' : 'bg-amber-50'"
        >
          <component
            :is="status.logged_in ? CheckCircle2 : AlertTriangle"
            class="mt-0.5 h-5 w-5 shrink-0"
            :class="status.logged_in ? 'text-emerald-600' : 'text-amber-600'"
          />
          <div>
            <p
              class="text-sm font-bold"
              :class="status.logged_in ? 'text-emerald-700' : 'text-amber-700'"
            >
              {{ status.logged_in ? '闲鱼已登录' : '闲鱼未登录' }}
            </p>
            <p class="mt-1 text-xs leading-relaxed text-slate-600">{{ status.message }}</p>
          </div>
        </div>

        <!-- 未登录时的操作指引 -->
        <div v-if="!status.logged_in && status.reachable" class="rounded-lg border border-slate-200 p-4">
          <p class="mb-2 text-sm font-semibold text-slate-700">怎么登录：</p>
          <ol class="list-inside list-decimal space-y-1 text-xs leading-relaxed text-slate-600">
            <li>切到那个「调试用的 Chrome」窗口（标题栏应该没有你的日常书签）</li>
            <li>在页面右上角点「登录」，用手机闲鱼 App 扫码</li>
            <li>登录成功后，这个页面会自动刷新成「已登录」</li>
          </ol>
        </div>

        <!-- Cookie 详情 -->
        <div v-if="status.logged_in" class="grid gap-4 sm:grid-cols-2">
          <div class="rounded-lg bg-slate-50 p-3">
            <p class="text-xs font-medium text-slate-500">账号凭证 (unb)</p>
            <p class="mt-1 text-sm font-bold text-slate-700">
              {{ status.unb ? fmtRemain(status.unb.remain_seconds) : '—' }}
            </p>
          </div>
          <div class="rounded-lg bg-slate-50 p-3">
            <p class="text-xs font-medium text-slate-500">请求令牌 (_m_h5_tk)</p>
            <p class="mt-1 text-sm font-bold text-slate-700">
              {{ status.token ? fmtRemain(status.token.remain_seconds) : '—' }}
            </p>
            <p class="mt-1 text-[11px] leading-snug text-slate-400">
              会在访问闲鱼时自动续期，不用管
            </p>
          </div>
        </div>
      </CardContent>

      <div class="flex items-center justify-between border-t border-slate-100 px-6 py-4">
        <span class="text-xs text-slate-400">每 10 秒自动刷新</span>
        <Button variant="outline" :disabled="isLoading" @click="load">
          <RefreshCcw class="mr-1.5 h-4 w-4" :class="{ 'animate-spin': isLoading }" />
          立即刷新
        </Button>
      </div>
    </Card>

    <Card v-else>
      <CardContent class="py-12 text-center text-sm text-slate-400">正在检查登录状态…</CardContent>
    </Card>
  </div>
</template>
