<script setup lang="ts">
/**
 * 品质筛选面板
 *
 * 用户原话：
 *   「品质相关我自己判断吧，这部分你可以做成负面筛选词供选择，
 *     可能发霉的啥的回收那边也要，毛利之类的当参考用，毕竟我要砍价。」
 *
 * 所以这里的定位很明确：
 *   勾选 ≠ 过滤掉。命中的商品仍会抓取、仍会显示，只是被标出来，
 *   让你拿着这些理由去砍价。
 */
import { onMounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { toast } from '@/components/ui/toast'
import { getQualityFilters, updateQualityFilters, type QualityFilterGroup } from '@/api/settings'

const groups = ref<QualityFilterGroup[]>([])
const selected = ref<Set<string>>(new Set())
const isLoading = ref(false)
const isSaving = ref(false)
const description = ref('')

async function load() {
  isLoading.value = true
  try {
    const data = await getQualityFilters()
    groups.value = data.groups
    selected.value = new Set(data.enabled || [])
    description.value = data.description
  } catch (e: any) {
    toast({ description: e?.message || '读取品质筛选失败' })
  } finally {
    isLoading.value = false
  }
}

function toggle(key: string) {
  const next = new Set(selected.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selected.value = next
}

async function save() {
  isSaving.value = true
  try {
    const res = await updateQualityFilters(Array.from(selected.value))
    description.value = res.description
    toast({ description: '已保存' })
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
      <CardTitle>品质筛选词</CardTitle>
      <CardDescription>
        勾选你关心的品质风险。命中的商品<strong>仍会抓取、仍会显示</strong>，
        只是会被打上标签 —— 这些标签就是你的砍价理由。
      </CardDescription>
    </CardHeader>

    <CardContent class="space-y-6">
      <div
        v-for="group in groups"
        :key="group.key"
        class="rounded-lg border border-slate-100 p-4"
      >
        <h4 class="mb-3 text-sm font-semibold text-slate-700">{{ group.label }}</h4>
        <div class="grid gap-3 sm:grid-cols-2">
          <label
            v-for="item in group.items"
            :key="item.key"
            class="flex cursor-pointer items-start gap-2 rounded-md p-2 transition-colors hover:bg-slate-50"
          >
            <input
              type="checkbox"
              class="mt-0.5 h-4 w-4 shrink-0 rounded border-slate-300 accent-indigo-600"
              :checked="selected.has(item.key)"
              @change="toggle(item.key)"
            />
            <div class="min-w-0">
              <div class="text-sm font-medium text-slate-700">{{ item.label }}</div>
              <div class="text-xs leading-relaxed text-slate-500">{{ item.hint }}</div>
            </div>
          </label>
        </div>
      </div>

      <div class="rounded-lg bg-slate-50 p-3 text-xs leading-relaxed text-slate-600">
        <p><strong>当前状态：</strong>{{ description || '未启用' }}</p>
        <p class="mt-1">
          提示：全部不勾也能用。不勾时工具只打基础标签，你照样能看到所有货。
        </p>
      </div>
    </CardContent>

    <div class="flex items-center justify-between border-t border-slate-100 px-6 py-4">
      <span class="text-xs text-slate-500">已选 {{ selected.size }} 项</span>
      <div class="flex gap-2">
        <Button variant="outline" :disabled="isLoading" @click="load">重新读取</Button>
        <Button :disabled="isSaving || isLoading" @click="save">
          {{ isSaving ? '保存中…' : '保存' }}
        </Button>
      </div>
    </div>
  </Card>
</template>
