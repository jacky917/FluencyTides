import { Button } from '../ui/button'

/** 區塊有多個欄位時先選一個（和 TG 先問新增哪一項相同）。Picks one field of a section. */
export function FieldChooser({ title, fields, onChoose, onCancel }: {
  title: string
  fields: { name: string; title: string }[]
  onChoose: (name: string) => void
  onCancel: () => void
}) {
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4"
      onClick={(event) => event.target === event.currentTarget && onCancel()}
      onKeyDown={(event) => event.key === 'Escape' && onCancel()}>
      <div role="dialog" aria-modal="true" aria-label={title} className="w-full max-w-sm space-y-3 rounded-xl border bg-background p-5 shadow-lg">
        <h3 className="text-lg font-semibold">{title}</h3>
        <div className="flex flex-wrap gap-2">
          {fields.map((field, index) => (
            <Button key={field.name} variant="outline" size="sm" autoFocus={index === 0} onClick={() => onChoose(field.name)}>
              {field.title}
            </Button>
          ))}
        </div>
        <div className="flex justify-end">
          <Button variant="ghost" size="sm" onClick={onCancel}>取消</Button>
        </div>
      </div>
    </div>
  )
}
