/**
 * 偏好設定頁面：網頁顯示方面的個人設定，存在這個瀏覽器（localStorage），不影響後端。
 * 包含外觀主題、側欄選單要顯示哪些頁面、大綱樣式（牌組樹與清單）、牌組樹外觀、卡面外框、卡片動畫（翻面與換卡）與劇情流程圖的聲音（語音、BGM 音量與
 * 自動播放的等待時間）；後端的工具與模型設定在「Tool Settings」。
 *
 * Preferences: per-browser display settings (localStorage). Backend tool
 * and model settings live on the Tool Settings page.
 */

import { useState } from 'react'
import { Check, RotateCcw } from 'lucide-react'
import { FaceTransition } from '../components/FaceTransition'
import { AutoPlaySettings, StoryVolumeRows } from '../components/story/StoryAudioSettings'
import { SCOPE_SELECT_CLASS } from '../components/shared/DeckScopeBar'
import { ThemeSwitch } from '../components/shared/ThemeSwitch'
import { Button } from '../components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../components/ui/card'
import { useCardLayerStrategy } from '../hooks/useCardLayerStrategy'
import { useDeckTreeLook } from '../hooks/useDeckTreeLook'
import { useFaceSettings } from '../hooks/useFaceSettings'
import { useHiddenNav } from '../hooks/useHiddenNav'
import { useOutlineStyleSettings } from '../hooks/useOutlineStyles'
import {
  DEFAULT_FACE_SETTINGS,
  FACE_SPEEDS,
  FACE_TRANSITIONS,
  type FaceOccasion,
  type FaceTransitionOption,
  type FaceTransitionSpeed,
  type FacePreference,
} from '../lib/faceTransitions'
import { CARD_LAYER_STRATEGIES, type CardLayerStrategy } from '../lib/cardLayers'
import { DECK_TREE_LOOKS, type DeckTreeLook } from '../lib/deckTreeLooks'
import { HIDEABLE_NAV_ITEMS } from '../lib/navMenu'
import {
  DEFAULT_OUTLINE_STYLE_SETTINGS,
  OUTLINE_DEVICES,
  OUTLINE_PAGES,
  OUTLINE_STYLES,
  type OutlineStyleId,
} from '../lib/outlineStyles'
import { cn } from '../lib/utils'

/**
 * 偏好設定頁面。Preferences page.
 * @returns 頁面 JSX。Page JSX.
 */
export default function Preferences() {
  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-3xl font-bold tracking-tight">偏好設定</h2>
        <p className="text-muted-foreground mt-2">網頁顯示方面的設定，只存在這個瀏覽器。</p>
      </div>
      <AppearanceSettings />
      <SidebarMenuSettings />
      <OutlineStyleSettings />
      <DeckTreeLookSettings />
      <CardLayerSettings />
      <CardAnimationSettings />
      <StoryFlowchartSettings />
    </div>
  )
}

/**
 * Story Flowchart（劇情流程圖）：人物語音與背景音樂的音量、自動播放的等待時間。和流程圖頁首的音量面板是同一份
 * 設定，三款遊戲共用。
 * The story flowchart's sound: voice and BGM volume, and the auto-play waits.
 * @returns 設定區塊 JSX。Section JSX.
 */
function StoryFlowchartSettings() {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">Story Flowchart</CardTitle>
        <CardDescription>
          劇情流程圖的聲音，三款遊戲共用；流程圖頁首的音量圖示也能調。預設照遊戲原版：語音 100%、BGM 50%。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <section className="max-w-md space-y-2">
          <h3 className="text-sm font-medium">音量</h3>
          <StoryVolumeRows />
        </section>
        <section className="space-y-2">
          <h3 className="text-sm font-medium">自動播放</h3>
          <p className="text-xs text-muted-foreground">
            台詞抽屜按「自動播放」後，一句一句往下播並自動捲動：有語音的等語音播完，沒有語音的等下面設定的時間。
          </p>
          <AutoPlaySettings />
        </section>
      </CardContent>
    </Card>
  )
}

/**
 * 側欄選單：可以把用不到的頁面從側欄藏起來。只影響側欄，從主頁或其他頁的連結照樣跳得過去。
 * Sidebar menu: hide pages from the sidebar; links elsewhere still reach them.
 * @returns 設定區塊 JSX。Section JSX.
 */
function SidebarMenuSettings() {
  const { hidden, setHidden } = useHiddenNav()
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">側欄選單</CardTitle>
        <CardDescription>
          取消勾選的頁面不會出現在左側選單；頁面本身照常可用，從主頁或其他頁面的連結點過去不受影響。
        </CardDescription>
      </CardHeader>
      <CardContent>
        <fieldset className="grid gap-2 sm:grid-cols-3">
          <legend className="sr-only">在側欄顯示的頁面</legend>
          {HIDEABLE_NAV_ITEMS.map((item) => {
            const shown = !hidden.includes(item.path)
            return (
              <label
                key={item.path}
                className={cn(
                  'flex cursor-pointer items-start gap-2 rounded-lg border p-3 transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
                  shown ? 'border-primary/60' : 'hover:border-foreground/30',
                )}
              >
                <input
                  type="checkbox"
                  checked={shown}
                  onChange={(e) => setHidden(item.path, !e.target.checked)}
                  className="sr-only"
                />
                <span
                  aria-hidden="true"
                  className={cn(
                    'mt-0.5 flex size-4 shrink-0 items-center justify-center rounded border',
                    shown ? 'border-primary bg-primary text-primary-foreground' : 'border-muted-foreground/50',
                  )}
                >
                  {shown && <Check className="size-3" />}
                </span>
                <span>
                  <span className="block text-sm font-medium">{item.label}</span>
                  <span className="block text-xs text-muted-foreground">{shown ? item.description : `${item.description}（已從側欄隱藏）`}</span>
                </span>
              </label>
            )
          })}
        </fieldset>
      </CardContent>
    </Card>
  )
}

/**
 * 外觀主題：跟著系統、亮色、暗色（頂端列只有亮、暗，選過就不再跟系統，要回去在這裡）。
 * The appearance theme, including "follow the system", which the header switch lacks.
 * @returns 設定區塊 JSX。Section JSX.
 */
function AppearanceSettings() {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">外觀</CardTitle>
        <CardDescription>
          網站的亮色或暗色主題；選「跟著系統」時依系統的深淺色外觀自動切換。Anki 的卡面本來就是暗色，兩種主題都一樣。
        </CardDescription>
      </CardHeader>
      <CardContent>
        <ThemeSwitch variant="full" />
      </CardContent>
    </Card>
  )
}

/**
 * 大綱樣式（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D6）：牌組樹、主題大綱、卡片清單的樣子，
 * 每個頁面的手機與電腦各選一個，選了立刻生效。一個頁面選的樣式套到那個頁面所有的大綱。
 * Outline styles: one per page and device, applied at once to every outline on that page.
 * @returns 設定區塊 JSX。Section JSX.
 */
function OutlineStyleSettings() {
  const { settings, setStyle, reset } = useOutlineStyleSettings()
  const isDefault = OUTLINE_PAGES.every(({ id: page }) =>
    OUTLINE_DEVICES.every(({ id: device }) => settings[page][device] === DEFAULT_OUTLINE_STYLE_SETTINGS[page][device]),
  )
  return (
    <Card>
      <CardHeader className="flex-row items-start justify-between gap-4 space-y-0">
        <div className="space-y-1.5">
          <CardTitle className="text-lg">大綱樣式</CardTitle>
          <CardDescription>
            牌組樹、主題大綱與卡片清單的樣子，每個頁面的手機（畫面疊成一欄）與電腦（並排）可以分開選。
            {OUTLINE_STYLES.map((option) => `「${option.label}」：${option.description}。`).join('')}
          </CardDescription>
        </div>
        <Button variant="ghost" size="sm" disabled={isDefault} onClick={reset}>
          <RotateCcw className="h-4 w-4" />
          恢復預設
        </Button>
      </CardHeader>
      <CardContent>
        <table className="w-full max-w-lg text-sm">
          <thead>
            <tr className="text-left text-xs text-muted-foreground">
              <th scope="col" className="pb-2 font-medium">
                頁面
              </th>
              {OUTLINE_DEVICES.map((device) => (
                <th key={device.id} scope="col" className="pb-2 font-medium" title={device.description}>
                  {device.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {OUTLINE_PAGES.map((page) => (
              <tr key={page.id} className="border-t">
                <th scope="row" className="py-2 pr-3 text-left align-middle font-normal">
                  <span className="block font-medium">{page.label}</span>
                  <span className="block text-xs text-muted-foreground">{page.description}</span>
                </th>
                {OUTLINE_DEVICES.map((device) => (
                  <td key={device.id} className="py-2 pr-3 align-middle">
                    <select
                      className={SCOPE_SELECT_CLASS}
                      aria-label={`${page.label}・${device.label}的大綱樣式`}
                      value={settings[page.id][device.id]}
                      onChange={(event) => setStyle(page.id, device.id, event.target.value as OutlineStyleId)}
                    >
                      {OUTLINE_STYLES.map((option) => (
                        <option key={option.id} value={option.id}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  )
}

/**
 * 牌組樹外觀（`lib/deckTreeLooks.ts`）：卡片頁與知識圖譜的牌組樹怎麼畫，手機與電腦分開選，預設都是原本的樣子。
 * The deck tree look of the card and graph pages, per device.
 * @returns 設定區塊 JSX。Section JSX.
 */
function DeckTreeLookSettings() {
  const { looks, setLook } = useDeckTreeLook()
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">牌組樹外觀</CardTitle>
        <CardDescription>
          卡片頁與知識圖譜左邊（手機上點開「牌組」）的牌組樹怎麼畫，手機（畫面疊成一欄時）與電腦（並排時）分開選。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {OUTLINE_DEVICES.map((device) => {
          const current = DECK_TREE_LOOKS.find((option) => option.id === looks[device.id])
          return (
            <div key={device.id} className="space-y-1.5">
              <label className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                <span className="w-10 text-sm font-medium">{device.label}</span>
                <select
                  className={SCOPE_SELECT_CLASS}
                  aria-label={`${device.label}的牌組樹外觀`}
                  value={looks[device.id]}
                  onChange={(event) => setLook(device.id, event.target.value as DeckTreeLook)}
                >
                  {DECK_TREE_LOOKS.map((option) => (
                    <option key={option.id} value={option.id}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
              {current && <p className="text-sm text-muted-foreground">{current.description}。</p>}
            </div>
          )
        })}
      </CardContent>
    </Card>
  )
}

/**
 * 卡面外框（`lib/cardLayers.ts`）：卡面疊了兩層卡片框，可以選拿掉其中一層，內容多一點顯示空間。只影響網頁。
 * The card-frame strategy: whether the web drops one of the two nested card frames.
 * @returns 設定區塊 JSX。Section JSX.
 */
function CardLayerSettings() {
  const { strategy, setStrategy } = useCardLayerStrategy()
  const current = CARD_LAYER_STRATEGIES.find((option) => option.id === strategy)
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">卡面外框</CardTitle>
        <CardDescription>
          {'Anki 的卡面在網頁上疊了兩層卡片框（外距、內距、邊框都重複一次）。拿掉其中一層，內容能多一點顯示空間，' +
            '手機上最明顯。只影響網頁，Anki 裡的樣子不變。'}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        <select
          className={SCOPE_SELECT_CLASS}
          aria-label="卡面外框的策略"
          value={strategy}
          onChange={(event) => setStrategy(event.target.value as CardLayerStrategy)}
        >
          {CARD_LAYER_STRATEGIES.map((option) => (
            <option key={option.id} value={option.id}>
              {option.label}
            </option>
          ))}
        </select>
        {current && <p className="text-sm text-muted-foreground">{current.description}。</p>}
      </CardContent>
    </Card>
  )
}

/** 兩種情境的標題與說明。Titles of the two occasions. */
const OCCASIONS: readonly { id: FaceOccasion; label: string; description: string }[] = [
  { id: 'flip', label: '翻面', description: '同一張卡片切換正面與背面時' },
  { id: 'switch', label: '換卡', description: '換到另一張卡片時（選卡、從卡面跳到其他筆記、返回上一張）' },
]

/**
 * 卡片動畫的設定：翻面與換卡各選一種動畫（每種附可點的預覽），速度共用。
 * Card animation settings: one animation per occasion (each with a live preview), a shared speed.
 * @returns 設定區塊 JSX。Section JSX.
 */
function CardAnimationSettings() {
  const { settings, reducedMotion, setSettings } = useFaceSettings()
  const isDefault =
    settings.flip === DEFAULT_FACE_SETTINGS.flip &&
    settings.switch === DEFAULT_FACE_SETTINGS.switch &&
    settings.speed === DEFAULT_FACE_SETTINGS.speed

  return (
    <Card>
      <CardHeader className="flex-row items-start justify-between gap-4 space-y-0">
        <div className="space-y-1.5">
          <CardTitle className="text-lg">卡片動畫</CardTitle>
          <CardDescription>卡片頁翻面與換卡時播放，可以分別選擇。點預覽區可以試看。</CardDescription>
        </div>
        <Button variant="ghost" size="sm" disabled={isDefault} onClick={() => setSettings(DEFAULT_FACE_SETTINGS)}>
          <RotateCcw className="h-4 w-4" />
          恢復預設
        </Button>
      </CardHeader>
      <CardContent className="space-y-6">
        {reducedMotion && (
          <p role="status" className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-800">
            系統開啟了「減少動態效果」，卡片頁不會播放動畫；這裡的設定在關閉該選項後生效。
          </p>
        )}

        {OCCASIONS.map((occasion) => (
          // 原生 radio：方向鍵切換、螢幕閱讀器讀得出選項；預覽鈕放在 label 外面
          <fieldset key={occasion.id} className="space-y-3">
            <legend className="mb-3">
              <span className="block text-sm font-medium">{occasion.label}</span>
              <span className="block text-xs text-muted-foreground">{occasion.description}</span>
            </legend>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {FACE_TRANSITIONS.map((option) => (
                <AnimationOption
                  key={option.id}
                  occasion={occasion.id}
                  option={option}
                  speed={settings.speed}
                  selected={settings[occasion.id] === option.id}
                  onSelect={() => setSettings({ [occasion.id]: option.id })}
                />
              ))}
            </div>
          </fieldset>
        ))}

        <SpeedPicker value={settings.speed} onChange={(speed) => setSettings({ speed })} />
      </CardContent>
    </Card>
  )
}

/**
 * 一種動畫的選項卡：名稱、說明與可點的預覽。
 * One animation option: its name, description and a clickable preview.
 * @returns 選項 JSX。Option JSX.
 */
function AnimationOption({
  occasion,
  option,
  speed,
  selected,
  onSelect,
}: {
  occasion: FaceOccasion
  option: FaceTransitionOption
  speed: FaceTransitionSpeed
  selected: boolean
  onSelect: () => void
}) {
  // 翻面的預覽在同一張卡片的正反面之間切換，換卡的預覽在兩張卡片的正面之間切換
  const [first, second]: readonly [PreviewFaceId, PreviewFaceId] =
    occasion === 'flip' ? ['front', 'back'] : ['front', 'next']
  const [face, setFace] = useState<PreviewFaceId>(first)
  const preview: FacePreference = { animation: option.id, speed }

  return (
    <div
      className={cn(
        'flex flex-col gap-3 rounded-lg border p-3 transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
        selected ? 'border-primary ring-1 ring-primary' : 'hover:border-foreground/30',
      )}
    >
      <button
        type="button"
        onClick={() => setFace((prev) => (prev === first ? second : first))}
        aria-label={`預覽${occasion === 'flip' ? '翻面' : '換卡'}的「${option.label}」`}
        // 翻頁會轉出卡面範圍，預覽區裁切在自己的框內
        className="overflow-hidden rounded-md bg-muted/60 p-3"
      >
        <FaceTransition
          value={face}
          resetKey={option.id}
          direction={face === second ? 1 : -1}
          preference={preview}
          faceClassName="rounded-md"
        >
          {(shown) => <PreviewFace face={shown} />}
        </FaceTransition>
      </button>
      <label className="flex cursor-pointer items-start gap-2">
        <input
          type="radio"
          name={`${occasion}-animation`}
          value={option.id}
          checked={selected}
          onChange={onSelect}
          className="sr-only"
        />
        <span
          aria-hidden="true"
          className={cn(
            'mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border',
            selected ? 'border-primary bg-primary text-primary-foreground' : 'border-muted-foreground/50',
          )}
        >
          {selected && <Check className="size-3" />}
        </span>
        <span>
          <span className="block text-sm font-medium">{option.label}</span>
          <span className="block text-xs text-muted-foreground">{option.description}</span>
        </span>
      </label>
    </div>
  )
}

/** 預覽用的迷你卡面：一張卡片的正反面，以及換卡時的另一張。The preview faces. */
type PreviewFaceId = 'front' | 'back' | 'next'

const PREVIEW_FACES: Readonly<Record<PreviewFaceId, { label: string; word: string; height: string }>> = {
  front: { label: '正面', word: '絡まる', height: 'h-16' },
  back: { label: '背面', word: 'からまる・纏住', height: 'h-24' },
  next: { label: '正面', word: '解ける', height: 'h-20' },
}

/**
 * 預覽用的迷你卡面（深色，與 Anki 卡面相近）。各面高度不同，看得出高度的過渡。
 * A miniature card face for previews; heights differ, showing the height tween.
 * @returns 卡面 JSX。Face JSX.
 */
function PreviewFace({ face }: { face: PreviewFaceId }) {
  const { label, word, height } = PREVIEW_FACES[face]
  return (
    <div
      className={cn('flex flex-col items-center justify-center rounded-md bg-[#1e1e1e] text-white shadow-sm', height)}
    >
      <span className="text-[10px] uppercase tracking-widest text-white/50">{label}</span>
      <span className="text-lg font-semibold">{word}</span>
    </div>
  )
}

/**
 * 動畫速度的分段選擇。The speed segmented control.
 * @returns 選擇器 JSX。Picker JSX.
 */
function SpeedPicker({ value, onChange }: { value: FaceTransitionSpeed; onChange: (speed: FaceTransitionSpeed) => void }) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      <span className="text-sm font-medium">速度</span>
      <fieldset className="inline-flex rounded-md border p-0.5">
        <legend className="sr-only">動畫速度</legend>
        {(Object.entries(FACE_SPEEDS) as [FaceTransitionSpeed, { label: string; ms: number }][]).map(([id, speed]) => (
          <label
            key={id}
            className={cn(
              'cursor-pointer rounded px-3 py-1 text-sm has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
              value === id ? 'bg-primary text-primary-foreground' : 'hover:bg-accent',
            )}
          >
            <input
              type="radio"
              name="flip-speed"
              value={id}
              checked={value === id}
              onChange={() => onChange(id)}
              className="sr-only"
            />
            {speed.label}
          </label>
        ))}
      </fieldset>
    </div>
  )
}
