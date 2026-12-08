import { lazy, Suspense } from 'react'
import { Routes, Route, Link, Navigate, useLocation } from 'react-router-dom'
import { LayoutDashboard, Network, Bot, Layers, SlidersHorizontal, GitBranch } from 'lucide-react'
import { Toaster } from './components/ui/sonner'
import { DraftWatcher } from './components/shared/DraftWatcher'
import { ThemeSwitch } from './components/shared/ThemeSwitch'
import { useApplyTheme } from './hooks/useTheme'
import { PersonFillDialog } from './components/person/PersonFillDialog'
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
  useSidebar,
} from './components/ui/sidebar'

// Pages
import Dashboard from './pages/Dashboard'
import { useHiddenNav } from './hooks/useHiddenNav'
import { visibleNavItems } from './lib/navMenu'
import KnowledgeGraph from './pages/KnowledgeGraph'
import ToolSettings from './pages/ToolSettings'
import Cards from './pages/Cards'
import Preferences from './pages/Preferences'
import StoryGraph, { StoryIndex } from './pages/StoryGraph'

// 主題預覽頁只在開發模式提供（fixtures 不進正式版）。Dev-only theme playground.
const StoryPlayground = import.meta.env.DEV ? lazy(() => import('./pages/StoryPlayground')) : null

const navItems = [
  { name: 'Dashboard', path: '/', icon: LayoutDashboard },
  { name: 'Cards', path: '/cards', icon: Layers },
  { name: 'Knowledge Graph', path: '/graph', icon: Network },
  { name: 'Story Flowchart', path: '/story', icon: GitBranch },
  { name: 'Tool Settings', path: '/tools', icon: Bot },
  { name: 'Preferences', path: '/preferences', icon: SlidersHorizontal },
]

/**
 * 左側的頁面選單（可收合；手機上是滑出的 Sheet）。
 * The page menu on the left (collapsible; a sliding sheet on mobile).
 * @returns 側邊欄 JSX。Sidebar JSX.
 */
function AppSidebar() {
  const location = useLocation()
  const { isMobile, setOpenMobile } = useSidebar()
  // 偏好設定可以隱藏部分項目；只是不出現在側欄，路由照常可用（從主頁或其他頁的連結跳過去不擋）
  const { hidden } = useHiddenNav()

  return (
    <Sidebar>
      <SidebarHeader className="p-6">
        <h1 className="text-2xl font-bold tracking-tight text-foreground">FluencyTides</h1>
        <p className="text-sm text-muted-foreground">Intelligent Anki</p>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup className="px-3">
          <SidebarMenu>
            {visibleNavItems(navItems, hidden).map((item) => (
              <SidebarMenuItem key={item.path}>
                <SidebarMenuButton asChild isActive={location.pathname === item.path || (item.path === '/story' && location.pathname.startsWith('/story/'))}>
                  {/* 手機上選了頁面就收起選單 */}
                  {/* 已經在這頁時連到目前的網址：不會清掉這頁記住的位置（例如卡片瀏覽的牌組與卡片） */}
                  <Link
                    to={location.pathname === item.path ? location.pathname + location.search : item.path}
                    onClick={() => isMobile && setOpenMobile(false)}
                  >
                    <item.icon />
                    <span>{item.name}</span>
                  </Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </SidebarGroup>
      </SidebarContent>
      <SidebarRail />
    </Sidebar>
  )
}

/**
 * 應用程式根元件：提供側邊欄導覽、路由切換與全域 Toast。
 * Application root component: provides sidebar navigation, routing, and global toasts.
 * @returns 應用程式版面 JSX。Application layout JSX.
 */
function App() {
  useApplyTheme()
  return (
    <SidebarProvider>
      <AppSidebar />
      <SidebarInset className="min-h-screen">
        {/* data-top-bar：換主題後讓手機重新取這條的顏色（lib/theme.ts 的 resampleTopBar）；緊接著的佔位在它暫時隱藏時頂替 */}
        <header
          data-top-bar
          className="sticky top-0 z-20 flex h-12 shrink-0 items-center gap-2 border-b bg-background/95 px-4 backdrop-blur">
          <SidebarTrigger title="展開／收起選單（Ctrl+B）" />
          <span className="font-bold md:hidden">FluencyTides</span>
          {/* 每一頁都看得到的主題切換；要回到跟著系統在偏好設定頁 */}
          <ThemeSwitch variant="header" className="ml-auto" />
        </header>
        <div data-top-bar-spacer aria-hidden className="hidden h-12 shrink-0 border-b bg-background" />
        <div className="flex-1 p-4 md:p-6">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/cards" element={<Cards />} />
            <Route path="/graph" element={<KnowledgeGraph />} />
            <Route path="/story" element={<StoryIndex />} />
            {StoryPlayground && (
              <Route path="/story/_playground" element={<Suspense fallback={null}><StoryPlayground /></Suspense>} />
            )}
            <Route path="/story/:gameId" element={<StoryGraph />} />
            <Route path="/tools" element={<ToolSettings />} />
            <Route path="/preferences" element={<Preferences />} />
            {/* 舊網址（LLM 模型設定頁）。The former LLM settings URL. */}
            <Route path="/llm-models" element={<Navigate to="/tools" replace />} />
            {/* 不存在的網址（打錯、已移除的頁面）回到首頁，不留空白畫面。Unknown URLs go home. */}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </div>
      </SidebarInset>

      {/* Global Toast Provider */}
      <Toaster />
      {/* 建卡草稿生成完成、草稿已不在的通知（全站） */}
      <DraftWatcher />
      {/* 人脈卡的「AI 整理」對話框（全站一個，從卡面、建卡畫面或通知打開） */}
      <PersonFillDialog />
    </SidebarProvider>
  )
}

export default App
