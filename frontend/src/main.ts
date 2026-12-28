import './styles/app.css'
import {start} from './core/store'
import {host} from './core/pluginHost'
import {titleBar} from './components/TitleBar'
import {sidebar} from './components/Sidebar'
import {watchTable} from './components/WatchTable'
import {logs} from './components/LogDrawer'
import {statusBar} from './components/StatusBar'
import {initTooltips} from './components/ModalToast'
import {initTheme} from './core/theme'

initTheme()
initTooltips()
titleBar()
sidebar()
watchTable()
logs()
statusBar()
host()
start()
console.log(
 '%c CortexScope Studio v3.4.10 %c Crafted by CrowieHuang & Antigravity · qiezibufu@gmail.com ',
 'background:#3574f0;color:#fff;font-weight:600;padding:2px 6px;border-radius:3px 0 0 3px',
 'background:#1e222a;color:#9da5b4;padding:2px 6px;border-radius:0 3px 3px 0'
)
