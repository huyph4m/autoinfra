import { createApp } from 'vue'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'
import '@vue-flow/controls/dist/style.css'
import '@vue-flow/minimap/dist/style.css'
import App from './App.vue'
import { applyTheme, useTheme } from './shell/composables/theme'
import { SHELL_FEATURES_KEY, createShellRouter } from './shell/router'
import './styles.css'

const { preference } = useTheme()
applyTheme(preference.value)

const { router, features } = createShellRouter()

const app = createApp(App)
app.provide(SHELL_FEATURES_KEY, features)
app.use(router)
app.mount('#app')
