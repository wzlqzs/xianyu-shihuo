import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { i18n } from './i18n'
import { installQuietWhenHidden } from './lib/quiet-when-hidden'
import './assets/main.css'

// 尽早安装：让页面在被隐藏（最小化/切走）时不再请求系统注意。
// 详见 lib/quiet-when-hidden.ts 里的说明 —— 这是为了修
// 「Edge 里点最小化会被立刻弹回来、任务栏一直闪」的问题。
installQuietWhenHidden()

const app = createApp(App)

app.use(router)
app.use(i18n)

app.mount('#app')
