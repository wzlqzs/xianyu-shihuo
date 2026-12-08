<script setup lang="ts">
/**
 * 反检测设置面板
 *
 * 设计目标：把「一天能抓多少」量化出来，避免无意识地把账号跑废。
 * 参数参考 BossHunter 的做法，但对闲鱼场景做了调整。
 */
import { onMounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { toast } from '@/components/ui/toast'
import { getAntiDetectSettings, updateAntiDetectSettings, type AntiDetectSettings } from '@/api/settings'

const isLoading = ref(false)
const isSaving = ref(false)

const form = ref<AntiDetectSettings>({
  daily_search_limit: 60,
  daily_detail_limit: 300,
  daily_page_limit: 400,
  failure_threshold: 3,
  risk_pause_min: 5,
  risk_pause_max: 10,
  interval_multiplier: 1.5,
  default_max_pages: 2,
})

async function load() {
  isLoading.value = true
  try {
    form.value = await getAntiDetectSettings()
  } catch (e: any) {
    toast({ description: e?.message || '读取反检测设置失败' })
  } finally {
    isLoading.value = false
  }
}

async function save() {
  // 前端先做基本校验，避免把明显不合理的值存进去
  if (form.value.risk_pause_min > form.value.risk_pause_max) {
    toast({ description: '风控暂停：最小值不能大于最大值' })
    return
  }
  if (form.value.daily_search_limit < 1 || form.value.daily_detail_limit < 1) {
    toast({ description: '每日上限必须大于 0' })
    return
  }
  if (form.value.interval_multiplier < 1) {
    toast({ description: '间隔倍率不能小于 1（1 = 标准速度）' })
    return
  }

  isSaving.value = true
  try {
    await updateAntiDetectSettings(form.value)
    toast({ description: '已保存，重启任务后生效' })
  } catch (e: any) {
    toast({ description: e?.message || '保存失败' })
  } finally {
    isSaving.value = false
  }
}

onMounted(load)
</script>

<template>
  <Card>
    <CardHeader>
      <CardTitle>反检测设置</CardTitle>
      <CardDescription>
        把「一天能抓多少」量化出来，避免无意识地把闲鱼账号跑废。
        参数越保守越安全，但也越慢。
      </CardDescription>
    </CardHeader>

    <CardContent class="space-y-6">
      <div class="grid gap-6 md:grid-cols-2">
        <!-- 每日上限 -->
        <div class="space-y-2">
          <Label for="daily-search">单日搜索页上限</Label>
          <Input id="daily-search" v-model.number="form.daily_search_limit" type="number" min="1" />
          <p class="text-xs text-slate-500">一天最多搜多少次。一次搜索 = 一个关键词一页。</p>
        </div>

        <div class="space-y-2">
          <Label for="daily-detail">单日详情页上限</Label>
          <Input id="daily-detail" v-model.number="form.daily_detail_limit" type="number" min="1" />
          <p class="text-xs text-slate-500">一天最多看多少个商品详情。详情页是最敏感的请求。</p>
        </div>

        <div class="space-y-2">
          <Label for="daily-page">单日页面访问总上限</Label>
          <Input id="daily-page" v-model.number="form.daily_page_limit" type="number" min="1" />
          <p class="text-xs text-slate-500">所有页面访问的总闸，包含搜索、详情、卖家主页。</p>
        </div>

        <div class="space-y-2">
          <Label for="pages">默认爬取页数</Label>
          <Input id="pages" v-model.number="form.default_max_pages" type="number" min="1" max="10" />
          <p class="text-xs text-slate-500">新建任务时默认翻几页。建议 2-3 页。</p>
        </div>
      </div>

      <div class="border-t border-slate-100 pt-6">
        <h4 class="mb-4 text-sm font-semibold text-slate-700">风控与重试</h4>
        <div class="grid gap-6 md:grid-cols-2">
          <div class="space-y-2">
            <Label for="fail-threshold">连续失败停止阈值</Label>
            <Input id="fail-threshold" v-model.number="form.failure_threshold" type="number" min="1" />
            <p class="text-xs text-slate-500">连续失败几次就自动暂停该任务。</p>
          </div>

          <div class="space-y-2">
            <Label for="interval">操作间隔倍率</Label>
            <Input id="interval" v-model.number="form.interval_multiplier" type="number" min="1" step="0.1" />
            <p class="text-xs text-slate-500">1.0 = 标准速度，越大越慢。默认 1.5。</p>
          </div>

          <div class="space-y-2">
            <Label>风控暂停范围（分钟）</Label>
            <div class="flex items-center gap-2">
              <Input v-model.number="form.risk_pause_min" type="number" min="1" class="w-24" />
              <span class="text-sm text-slate-500">至</span>
              <Input v-model.number="form.risk_pause_max" type="number" min="1" class="w-24" />
            </div>
            <p class="text-xs text-slate-500">
              撞到风控后在这个区间内随机等一段。随机比固定更难被识别。
            </p>
          </div>
        </div>
      </div>

      <div class="rounded-lg bg-amber-50 p-3 text-xs leading-relaxed text-amber-800">
        <strong>推荐值：</strong>单日搜索 ≤ 60、详情 ≤ 300、间隔倍率 ≥ 1.5。
        如果你的账号是新的或等级较低，建议再打五折。调得太激进，账号很容易被临时限流。
      </div>
    </CardContent>

    <div class="flex justify-end gap-2 border-t border-slate-100 px-6 py-4">
      <Button variant="outline" :disabled="isLoading" @click="load">重新读取</Button>
      <Button :disabled="isSaving || isLoading" @click="save">
        {{ isSaving ? '保存中…' : '保存设置' }}
      </Button>
    </div>
  </Card>
</template>
