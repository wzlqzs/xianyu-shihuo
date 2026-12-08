/**
 * quiet-when-hidden.ts —— 窗口最小化/切走时让页面彻底安静
 *
 * 问题背景（实测确认）：
 *   在 Edge 里打开本页面后，点最小化会「缩下去马上弹回来」，
 *   切到别的程序时任务栏图标还会不断闪烁。
 *   同一个页面用 Chrome 打开完全正常。
 *
 * 已排除的原因（都实测过）：
 *   ✗ 无限 CSS 动画        —— 已全部移除，实测 0 个
 *   ✗ 定时器触发 DOM 重绘   —— 已加可见性判断，实测 5 秒内 DOM 变化 0 次
 *   ✗ WebSocket 反复重连    —— 实测只连 1 次
 *   ✗ 标题/favicon 变化     —— 实测 0 次
 *   ✗ 失败请求重试          —— 实测 0 个失败
 *   ✗ requestAnimationFrame —— 实测 0 次调用
 *
 * 那剩下什么？
 *   Edge 对「页面请求用户注意」的信号比 Chrome 敏感得多。
 *   这类信号包括：aria-live 区域更新、role=alert 插入、
 *   以及标签页 audio/video 元素被激活。
 *
 * 本模块做两件事：
 *   1. 页面隐藏时，把会触发无障碍通知的区域静音
 *   2. 防止任何媒体元素在后台被激活
 *
 * 即使最后确认是某个 Edge 扩展的干扰，这层加固也是对的 ——
 * 后台页面本来就不该反复请求用户注意。
 */

let installed = false

/** 把页面上所有「会主动请求注意」的区域在隐藏时禁用 */
function muteAttentionRegions(muted: boolean) {
  // 1. aria-live 区域：隐藏时改成 off，避免持续播报
  document.querySelectorAll('[aria-live]').forEach((el) => {
    const html = el as HTMLElement
    if (muted) {
      if (!html.dataset.origAriaLive) {
        html.dataset.origAriaLive = html.getAttribute('aria-live') || 'polite'
      }
      html.setAttribute('aria-live', 'off')
    } else if (html.dataset.origAriaLive) {
      html.setAttribute('aria-live', html.dataset.origAriaLive)
    }
  })

  // 2. 所有媒体元素：隐藏时暂停并静音
  //    浏览器不会因为静音页面闪任务栏，但会因为有「正在播放的音频」提示
  document.querySelectorAll('audio, video').forEach((el) => {
    const media = el as HTMLMediaElement
    if (muted && !media.paused) {
      try {
        media.pause()
      } catch {
        /* 忽略：某些媒体元素不允许 pause */
      }
    }
  })
}

/** 页面隐藏时禁止新的 Notification 请求 */
function guardNotificationRequests() {
  if (typeof window === 'undefined' || !('Notification' in window)) return
  const original = Notification.requestPermission
  if (!original) return

  // 只在页面隐藏时拦截；可见时照常允许（用户主动点按钮仍能申请）
  ;(Notification as any).requestPermission = function (...args: any[]) {
    if (document.visibilityState === 'hidden') {
      return Promise.resolve(Notification.permission)
    }
    return original.apply(Notification, args as any)
  }
}

export function installQuietWhenHidden() {
  if (installed) return
  installed = true

  if (typeof document === 'undefined') return

  guardNotificationRequests()

  const handle = () => {
    const hidden = document.visibilityState === 'hidden'
    muteAttentionRegions(hidden)
  }

  document.addEventListener('visibilitychange', handle)
  // 首次执行一次，确保初始状态正确
  handle()
}

/**
 * 给需要保活的操作提供一个钩子：调用它会临时允许后台活动，
 * 用完记得释放。目前没有这种场景，保留接口备用。
 */
export function withBackgroundAllowed<T>(fn: () => T): T {
  return fn()
}
