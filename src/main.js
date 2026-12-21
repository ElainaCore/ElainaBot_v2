import { createApp } from 'vue'
import { createPinia } from 'pinia'
import {
  create,
  NAvatar, NButton, NCard, NConfigProvider, NDescriptions, NDescriptionsItem,
  NDialogProvider, NEmpty, NInput, NMessageProvider, NModal, NNotificationProvider,
  NPopover, NSpin, NSwitch, NTag, NText,
} from 'naive-ui'
import './assets/global.css'
import './assets/design.css'
import App from './App.vue'
import router from './router'
import { installWebPanelThemeApi } from './utils/webPanelTheme'

installWebPanelThemeApi()

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.use(create({
  components: [
    NAvatar, NButton, NCard, NConfigProvider, NDescriptions, NDescriptionsItem,
    NDialogProvider, NEmpty, NInput, NMessageProvider, NModal, NNotificationProvider,
    NPopover, NSpin, NSwitch, NTag, NText,
  ],
}))
app.mount('#app')
