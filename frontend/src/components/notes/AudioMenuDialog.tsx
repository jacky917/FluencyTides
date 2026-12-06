import { Button } from '../ui/button'
import type { AudioMenu, AudioMenuClip } from '../../lib/deepLinks'

/**
 * 卡面頭像列的「⋯」選單（和 TG 的「⋯」選單相同）：上傳語音，或選一段語音刪掉（刪除另外確認）。
 * The more menu of a card face's avatar row: upload a clip, or pick one to delete.
 */
export function AudioMenuDialog({ menu, onUpload, onDelete, onCancel }: {
  menu: AudioMenu
  /** 打開加音檔對話框（`menu.upload` 不是 null 時才會呼叫）。Opens the add-audio dialog. */
  onUpload: () => void
  /** 選了一段語音要刪。A clip was picked for deletion. */
  onDelete: (clip: AudioMenuClip) => void
  onCancel: () => void
}) {
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4"
      onClick={(event) => event.target === event.currentTarget && onCancel()}
      onKeyDown={(event) => event.key === 'Escape' && onCancel()}>
      <div role="dialog" aria-modal="true" aria-label={menu.title} className="w-full max-w-sm space-y-3 rounded-xl border bg-background p-5 shadow-lg">
        <div className="space-y-1">
          <h3 className="text-lg font-semibold">⋯ {menu.title}</h3>
          {menu.subtitle && <p className="line-clamp-2 text-sm text-muted-foreground">{menu.subtitle}</p>}
        </div>
        {menu.upload !== null && (
          <Button variant="outline" size="sm" className="w-full justify-start" autoFocus onClick={onUpload}>
            📤 上傳語音（mp3、m4a 等音檔）
          </Button>
        )}
        {menu.clips.length > 0 ? (
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">刪除語音（{menu.clips.length} 段）</p>
            <div className="flex flex-col gap-2">
              {menu.clips.map((clip, index) => (
                <Button key={clip.label} variant="outline" size="sm" className="justify-start"
                  autoFocus={menu.upload === null && index === 0} onClick={() => onDelete(clip)}>
                  🗑️ {clip.label}
                </Button>
              ))}
            </div>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">這一列還沒有語音。</p>
        )}
        <div className="flex justify-end">
          <Button variant="ghost" size="sm" onClick={onCancel}>取消</Button>
        </div>
      </div>
    </div>
  )
}
