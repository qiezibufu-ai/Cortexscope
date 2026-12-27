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
