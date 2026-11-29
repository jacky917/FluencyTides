/**
 * `/story` 遊戲清單的沉浸式卡片：卡片底是同一張宣傳圖的模糊放大版（每款遊戲自帶色調），
 * 上面放清晰的 16:9 封面、名稱與功能標籤。宣傳圖由後端 `GET .../art/{name}` 提供
 * （`backend/scripts/story/make_game_art.py` 產生）；讀不到時改顯示沒有圖的版本。
 *
 * An immersive game card: a blurred copy of the key art as the backdrop, the sharp
 * 16:9 cover on top. Falls back to a plain card when the art is missing.
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { GitBranch } from 'lucide-react'
import { StoryAPI } from '../../api/story'
import { gameFeatureLabels, gameSubtitle } from '../../lib/storyGames'
import { cn } from '../../lib/utils'
import type { StoryGameSummary } from '../../types/story'

/**
 * 一款遊戲的卡片。One game card.
 * @param game - 遊戲。The game.
 * @returns 連到該遊戲流程圖的卡片。A card linking to the game's flowchart.
 */
export function StoryGameCard({ game }: { game: StoryGameSummary }) {
  const [artFailed, setArtFailed] = useState(false)
  const small = StoryAPI.artUrl(game.game_id, 'cover-640x360')
  const large = StoryAPI.artUrl(game.game_id, 'cover-1280x720')
  const subtitle = gameSubtitle(game)
  const labels = gameFeatureLabels(game)

  return (
    <Link
      to={`/story/${encodeURIComponent(game.game_id)}`}
      className={cn(
        'group relative isolate block overflow-hidden rounded-2xl border p-3.5 transition-[border-color,box-shadow,transform] duration-200',
        'hover:-translate-y-0.5 hover:border-tint-border hover:shadow-lg',
        'focus-visible:border-focus focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
      )}
    >
      {!artFailed && (
        // 模糊底圖用小張封面就夠；往外多 20px 免得模糊的邊緣透出卡片底色
        <div aria-hidden className="absolute -inset-5 -z-20 bg-cover bg-center opacity-55 blur-2xl saturate-[1.2]"
          style={{ backgroundImage: `url("${small}")` }} />
      )}
      <div aria-hidden className="absolute inset-0 -z-10 bg-background/55" />

      <div className="overflow-hidden rounded-xl shadow-[0_6px_18px_rgba(0,0,0,0.25)]">
        {artFailed ? (
          <div className="flex aspect-video items-center justify-center bg-muted text-muted-foreground">
            <GitBranch className="h-10 w-10" aria-hidden />
          </div>
        ) : (
          <img
            src={small}
            srcSet={`${small} 640w, ${large} 1280w`}
            sizes="(min-width: 768px) 420px, 100vw"
            alt=""
            loading="lazy"
            decoding="async"
            onError={() => setArtFailed(true)}
            className="aspect-video w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
          />
        )}
      </div>

      <div className="mt-2.5 text-[17px] font-extrabold leading-snug">{game.title}</div>
      {subtitle && <div lang="ja" className="text-[13px] text-muted-foreground">{subtitle}</div>}
      {labels.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {labels.map((label) => (
            <span key={label} className="rounded-full bg-muted/80 px-2 py-0.5 text-[11px] text-muted-foreground">{label}</span>
          ))}
        </div>
      )}
    </Link>
  )
}
