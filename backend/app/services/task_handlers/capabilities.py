"""Capability declarations of handlers and creators (handlers plan D2, handler/creator split plan D2).

Handler 與 creator 的能力宣告（handlers 計畫書 D2、handler 拆分計畫書 D2）。

A handler declares, as its ``CAPABILITIES`` class attribute (``HandlerCapabilities``), what the service layer may
do with the cards it owns once they exist: read, update fields, delete, named actions, search, and the graph.
These apply to every note type the handler owns. A creator declares, as its own ``CAPABILITIES``
(``CreatorCapabilities``), how cards are created: the create flow and the web "AI 整理". A declaration checks its
own shape on construction (for example, offering create without the web channel requires a reason); the
registry checks at registration time that the declaration matches the implementation.

handler 以類別屬性 ``CAPABILITIES``（``HandlerCapabilities``）宣告卡片建好之後服務層能做什麼：讀取、
修改欄位、刪除、具名動作、搜尋與圖譜，對它負責的所有筆記類型一體適用。creator 以自己的 ``CAPABILITIES``
（``CreatorCapabilities``）宣告怎麼建卡：建卡流程與網頁的「AI 整理」。宣告本身在建立時就檢查形狀
（例如開放建卡卻不能從網頁建時一定要寫原因）；宣告與實作是否一致由註冊表在註冊時檢查。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from pydantic import BaseModel

#: The channels a card can be created from: the web, TG, and local scripts.
#: 建卡管道：網頁、TG、本機腳本。
Channel = Literal["web", "tg", "script"]
CHANNELS: tuple[str, ...] = ("web", "tg", "script")

#: The default reason for an operation that is not offered and has no reason given.
#: 不開放、又沒寫原因時的預設原因。
NOT_OFFERED = "尚未開放"


def _default_reason(instance: object, supported: bool, reason: str | None) -> None:
    """Fill in ``NOT_OFFERED`` for an operation that is not offered and has no reason.

    不開放又沒寫原因時補上 ``NOT_OFFERED``。

    An offered operation is left alone (the API's ``reason`` is null).

    開放時不補（API 的 ``reason`` 為 null）。
    """
    if not supported and not reason:
        object.__setattr__(instance, "reason", NOT_OFFERED)


@dataclass(frozen=True)
class Operation:
    """Whether one operation is offered.

    一項操作是否開放。

    An operation that is not offered always has a reason (in Chinese, shown as is by the frontend), which is
    ``NOT_OFFERED`` when none is given.

    不開放時必有原因（中文，前端直接顯示），沒寫就是 ``NOT_OFFERED``。

    Attributes:
        supported: whether the operation is offered
            是否開放
        reason: why it is not offered
            不開放的原因
    """

    supported: bool = False
    reason: str | None = None

    def __post_init__(self) -> None:
        """Fill in the default reason when needed.

        需要時補上預設原因。
        """
        _default_reason(self, self.supported, self.reason)


@dataclass(frozen=True)
class CreateCapability:
    """The card creation capability.

    建卡能力。

    Attributes:
        supported: whether the service layer (web and TG) can create cards
            服務層（網頁與 TG）能否建卡
        channels: the channels cards can actually be created from (a description for people)
            實際能從哪些管道建立（給人看的說明）
        flow: ``"form"`` means submitting one form is enough; ``"preview"`` means the LLM result is reviewed
            and ticked first (the web preview flow asks ``/draft`` for a draft through the ``DRAFT_PARAMS``
            form, then creates the card after ticking)
            ``"form"`` 一張表單送出即可；``"preview"`` 先看 LLM 結果再勾選（網頁的預覽流程先以
            ``DRAFT_PARAMS`` 的表單向 ``/draft`` 要草稿，勾選後再建卡）
        deck: ``"selected"`` creates in the chosen deck; ``"fixed"`` always uses ``fixed_deck``
            ``"selected"`` 建在指定牌組；``"fixed"`` 固定在 ``fixed_deck``
        fixed_deck: the deck when ``deck`` is ``"fixed"``
            ``deck`` 為 ``"fixed"`` 時的牌組
        note_type: the note type created
            建出的筆記類型
        reason: why it is not offered (``NOT_OFFERED`` when not given), or, when offered but not from the web,
            where to create instead
            不開放的原因（沒寫時為 ``NOT_OFFERED``），或開放但不能從網頁建立時的說明
    """

    supported: bool = False
    channels: tuple[Channel, ...] = ()
    flow: Literal["form", "preview"] | None = None
    deck: Literal["selected", "fixed"] | None = None
    fixed_deck: str | None = None
    note_type: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        """Check the shape of this declaration and fill in the default reason.

        檢查此宣告的形狀並補上預設原因。

        Raises:
            ValueError: if a channel is unknown, an offered create lacks ``note_type``, ``flow``, ``deck`` or
                (for a fixed deck) ``fixed_deck``, has neither ``web`` nor ``tg``, lacks ``web`` without a
                ``reason``, or ``web`` is listed while create is not offered
                若有不認得的管道、開放建卡卻缺 ``note_type``、``flow``、``deck`` 或（固定牌組時）
                ``fixed_deck``、沒有 ``web`` 也沒有 ``tg``、沒有 ``web`` 又沒寫 ``reason``，或不開放卻列了
                ``web``
        """
        unknown = [c for c in self.channels if c not in CHANNELS]
        if unknown:
            raise ValueError(f"不認得的建卡管道：{unknown}")
        _default_reason(self, self.supported, self.reason)
        if self.supported:
            if not self.note_type or self.flow is None or self.deck is None:
                raise ValueError("開放建卡時必須宣告 note_type、flow、deck")
            if self.deck == "fixed" and not self.fixed_deck:
                raise ValueError("deck 為 fixed 時必須宣告 fixed_deck")
            if not ({"web", "tg"} & set(self.channels)):
                raise ValueError("開放建卡時 channels 至少要有 web 或 tg（服務層的管道）")
            if "web" not in self.channels and not self.reason:
                raise ValueError("開放建卡但不能從網頁建卡時必須寫 reason，說明要去哪裡建")
        if "web" in self.channels and not self.supported:
            raise ValueError("channels 含 web 時必須開放建卡")


@dataclass(frozen=True)
class GraphCapability:
    """The graph capability.

    圖譜能力。

    Attributes:
        supported: whether the graph is offered
            是否開放圖譜
        links: whether the graph has relation links (only then does the frontend show operations such as
            creating links)
            是否有關聯連線（前端才顯示建立連線等操作）
        layout: how the frontend lays the graph out: ``"force"`` (a force-directed network) or ``"tree"`` (a
            left-to-right tree of cards and child decks, with a depth setting; the handler must override
            ``execute_read_graph``)
            前端怎麼排版：``"force"``（力導向網路）或 ``"tree"``（由左往右的卡片與子牌組樹，可設層數；handler 必須
            覆寫 ``execute_read_graph``）
        reason: why it is not offered
            不開放的原因
    """

    supported: bool = False
    links: bool = False
    layout: Literal["force", "tree"] = "force"
    reason: str | None = None

    def __post_init__(self) -> None:
        """Fill in the default reason and check ``links``.

        補上預設原因並檢查 ``links``。

        Raises:
            ValueError: if ``links`` is declared while the graph is not offered
                若不開放圖譜卻宣告了 ``links``
        """
        _default_reason(self, self.supported, self.reason)
        if self.links and not self.supported:
            raise ValueError("links 只能在開放圖譜時宣告")
        if self.layout == "tree" and self.links:
            raise ValueError("樹狀圖譜（layout='tree'）的連線是上下層，不能同時宣告 links")


@dataclass(frozen=True)
class HandlerCapabilities:
    """What the service layer may do with a handler's cards once they exist.

    卡片建好之後，服務層能對 handler 的卡片做什麼。

    By default only reading is offered (the base class's standard read, which can read any note type). How cards
    are created is declared by creators (``CreatorCapabilities``), not here.

    預設只開放讀取（基底的標準讀取，任何筆記類型都能讀）。怎麼建卡由 creator 宣告（``CreatorCapabilities``），
    不在這裡。

    Attributes:
        read: reading a note
            讀取筆記
        update_fields: updating fields as text
            以文字修改欄位
        delete: deleting a note
            刪除筆記
        actions: the named update actions
            具名的修改動作
        graph: the graph
            圖譜
    """

    read: Operation = field(default_factory=lambda: Operation(supported=True))
    update_fields: Operation = field(default_factory=Operation)
    #: Editing JSON fields through a web form (json_field_editor plan D2); field formats: see ``JSON_FIELD_SPECS``.
    #: 網頁以表單編輯 JSON 欄位（json_field_editor 計畫 D2）；欄位格式見 ``JSON_FIELD_SPECS``。
    update_json: Operation = field(default_factory=Operation)
    delete: Operation = field(default_factory=Operation)
    actions: tuple[str, ...] = ()
    #: Field search on the web card page (click a field, type a keyword); searchable fields: see
    #: ``BaseHandler.search_fields``.
    #: 網頁卡片頁的欄位搜尋（點欄位、輸入關鍵字）；可搜尋的欄位見 ``BaseHandler.search_fields``。
    search: Operation = field(default_factory=Operation)
    graph: GraphCapability = field(default_factory=GraphCapability)

    def to_dict(self) -> dict[str, object]:
        """Return the shape the API returns, with tuples turned into lists.

        轉成 API 回傳的形狀（tuple 轉成 list）。

        Returns:
            the capabilities as a dict
            能力字典
        """
        return _lists(asdict(self))


@dataclass(frozen=True)
class CreatorCapabilities:
    """How a creator creates cards.

    creator 怎麼建卡。

    By default nothing is offered.

    預設都不開放。

    Attributes:
        create: creating cards
            建卡
        fill: the web "AI 整理" dialog
            網頁的「AI 整理」對話框
    """

    create: CreateCapability = field(default_factory=CreateCapability)
    #: The web "AI 整理" dialog (``docs/wip/person_llm_fill_FEAT_2026-11-23.md``): a description is organized by the
    #: LLM into proposals that are edited and ticked before writing, to an existing note or a new one. Only person
    #: cards offer it; it shares the site-wide draft slot with the preview flow, which is why it belongs to the
    #: creator (handler/creator split plan D2).
    #: 網頁的「AI 整理」對話框（``docs/wip/person_llm_fill_FEAT_2026-11-23.md``）：一段描述經 LLM 整理成建議，編輯、
    #: 勾選後寫進現有的筆記或建一張新的。目前只有人脈卡開放；和預覽流程共用全站一份草稿的槽位，所以歸 creator
    #: （handler 拆分計畫書 D2）。
    fill: Operation = field(default_factory=Operation)

    def to_dict(self) -> dict[str, object]:
        """Return the shape the API returns, with tuples turned into lists.

        轉成 API 回傳的形狀（tuple 轉成 list）。

        Returns:
            the capabilities as a dict
            能力字典
        """
        return _lists(asdict(self))


@dataclass(frozen=True)
class JsonFieldSpec:
    """The format of one JSON field: each item's Pydantic model, a title, the ordering, and the time keys.

    一個 JSON 欄位的格式：每一筆資料的 Pydantic 模型、標題、排序方式與時間欄位（json_field_editor 計畫 D1、
    person_list_reorder 計畫書 D3）。

    The model should set ``extra="allow"``, so that keys in existing data that the model does not list are kept
    as they are when saved through the web.

    模型建議設 ``extra="allow"``：既有資料有模型沒列出的鍵時，經網頁儲存也原樣保留。

    How the order is changed (``reorder``, person_list_reorder plan D3):

    - ``manual`` (default): the web editor's move up and move down, saved with the whole field.
    - ``segmented``: the card face shows the list in segments (for example valid entries above struck-out ones);
      an item moves only within its segment, one write per move (the handler's ``move_item`` action and
      :meth:`~app.services.task_handlers.base.BaseHandler.item_segments`).
    - ``fixed``: the card face orders the list itself (for example by time), so it cannot be changed by hand.

    怎麼調順序（``reorder``，person_list_reorder 計畫書 D3）：

    - ``manual``（預設）：網頁編輯器的上移、下移，和整欄一起儲存。
    - ``segmented``：卡面分段顯示（例如有效的在上、劃掉的在下），一筆只能在自己那一段裡移動，每移一次寫一次
      （handler 的 ``move_item`` 動作與 ``BaseHandler.item_segments``）。
    - ``fixed``：卡面自己排（例如依時間），不能手動調。

    Attributes:
        item: the Pydantic model of each item
            每一筆資料的 Pydantic 模型
        title: the field's display title
            欄位的顯示標題
        reorder: how the order is changed (see above)
            怎麼調順序（見上）
        segments: the segment names in card-face order; required exactly when ``reorder`` is ``segmented``
            段名，依卡面的順序；``reorder`` 是 ``segmented`` 時才有、也一定要有
        time_keys: the item keys holding the item's time, for "change the time"; empty when it has none
            記那一筆時間的鍵，「改時間」用；沒有時為空
    """

    item: type[BaseModel]
    title: str
    reorder: Literal["manual", "segmented", "fixed"] = "manual"
    segments: tuple[str, ...] = ()
    time_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Check that segments go with ``segmented``, are not repeated, and that the time keys are item keys.

        檢查段名和 ``segmented`` 一起出現、不重複，時間的鍵是項目的鍵。

        Raises:
            ValueError: if the declaration is inconsistent
                若宣告不一致
        """
        if (self.reorder == "segmented") != bool(self.segments):
            raise ValueError(f"{self.title}：segments 要和 reorder='segmented' 一起宣告")
        if len(set(self.segments)) != len(self.segments):
            raise ValueError(f"{self.title}：段名重複")
        missing = [key for key in self.time_keys if key not in self.item.model_fields]
        if missing:
            raise ValueError(f"{self.title}：time_keys 有項目沒有的鍵 {missing}")


@dataclass(frozen=True)
class CardToggle:
    """A card-face switch stored as a tag (card_face_deep_links plan D4).

    存在標籤裡的卡面開關（card_face_deep_links 計畫書 D4）。

    The handler declares its switches, so the web page never needs to know the tag names: it reads each switch's
    state from the note detail (``toggles``) and flips one with the ``set_toggle`` action. A switch is on exactly
    when its tag is on the note. A switch without fields is one tag for the whole note; a switch with fields has
    one tag per field (``tag`` + field name).

    handler 宣告自己的開關，網頁不必知道標籤名稱：從筆記詳情（``toggles``）讀每個開關的狀態，用 ``set_toggle``
    動作切換。標籤在筆記上就是開。沒有欄位的開關是整張筆記一個標籤；有欄位的開關每個欄位一個標籤
    （``tag`` 接上欄位名）。

    Attributes:
        name: the key used by the API, for example ``text_unmasked``
            API 用的鍵，例如 ``text_unmasked``
        title: the label shown on the web page
            網頁顯示的名稱
        tag: the tag (without fields), or the tag prefix (with fields)
            標籤（沒有欄位時），或標籤前綴（有欄位時）
        fields: the fields that each have their own switch; empty means one switch for the whole note
            各自有開關的欄位；空的表示整張筆記一個開關
    """

    name: str
    title: str
    tag: str
    fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Check that the switch can only ever produce single, well-formed tags.

        檢查這個開關只會產生單一、格式正確的標籤。

        AnkiConnect splits tags on whitespace, so a space in the tag or a field would let ``set_toggle`` touch tags
        nobody declared.

        AnkiConnect 以空白切開標籤：標籤或欄位含空白時，``set_toggle`` 就會動到沒有宣告的標籤。

        Raises:
            ValueError: if the name or tag is empty, the name, tag or a field contains whitespace, or a field repeats
                若名稱或標籤是空的、名稱、標籤或欄位含空白，或欄位重複
        """
        if not self.name or not self.tag:
            raise ValueError("卡面開關的 name 與 tag 不能是空的")
        if any(not part or any(ch.isspace() for ch in part) for part in (self.name, self.tag, *self.fields)):
            raise ValueError(f"卡面開關 {self.name!r} 的名稱、標籤與欄位不能含空白：{self.tag!r} {self.fields}")
        if len(set(self.fields)) != len(self.fields):
            raise ValueError(f"卡面開關 {self.name!r} 的欄位重複：{self.fields}")

    def tags(self) -> tuple[str, ...]:
        """Return every tag behind this switch (one per field, or the single tag).

        回傳這個開關背後的所有標籤（每個欄位一個，或唯一的那個）。

        Returns:
            the tags
            標籤
        """
        return tuple(self.tag_for(field) for field in (self.fields or (None,)))

    def tag_for(self, field: str | None) -> str:
        """Return the tag behind this switch for one field (or the whole note).

        回傳這個開關在某個欄位（或整張筆記）的標籤。

        Args:
            field: the field; ``None`` for a switch without fields
                欄位；沒有欄位的開關為 ``None``

        Returns:
            the tag
            標籤

        Raises:
            ValueError: if a field is given to a switch without fields, none is given to a switch with fields, or
                the field has no switch
                若沒有欄位的開關給了欄位、有欄位的開關沒給，或那個欄位沒有開關
        """
        if not self.fields:
            if field is not None:
                raise ValueError(f"「{self.title}」不分欄位，不能指定欄位 {field}")
            return self.tag
        if field not in self.fields:
            raise ValueError(f"「{self.title}」沒有這個欄位：{field}")
        return self.tag + field


#: Reserved field-search keys: ``*`` matches any field and ``#`` matches tags; ``SEARCH_FIELDS`` may not use them.
#: 欄位搜尋的保留鍵：``*`` 比對任何欄位，``#`` 比對標籤；``SEARCH_FIELDS`` 不能用。
ANY_FIELD_KEY = "*"
TAG_SEARCH_KEY = "#"


@dataclass(frozen=True)
class SearchField:
    """One field button of the web field search: the Anki fields it matches (any one containing the keyword).

    網頁欄位搜尋的一個欄位按鈕：搜尋時比對哪些 Anki 欄位（任一個包含關鍵字就算）。

    Attributes:
        key: the key used by the API (alphanumeric; ``*`` and ``#`` are reserved for "any field" and "tags")
            API 用的鍵（英數字；``*``、``#`` 保留給「任何欄位」與「標籤」）
        title: the label on the button
            按鈕上的名稱
        fields: the Anki fields matched (with several, any one containing the keyword is enough, for example
            "name" matching the names in each language)
            比對的 Anki 欄位（多個時任一個包含即可，例如「名字」比對各語言的姓名）
    """

    key: str
    title: str
    fields: tuple[str, ...]


@dataclass(frozen=True)
class GraphSpec:
    """Which fields graph nodes use (handlers plan D12).

    圖譜節點取哪些欄位（handlers 計畫書 D12）。

    For items left undeclared, the label shows the nid and there is no subtitle or part of speech.

    沒宣告的項目：名稱顯示 nid、沒有副標與詞性。

    Attributes:
        default_label: the field node labels use by default
            節點名稱預設取的欄位
        subtitle: the subtitle field (shown on hover, under the API's existing ``translation`` key)
            副標欄位（滑鼠移上去顯示，沿用 API 的 ``translation`` 鍵）
        pos: the part-of-speech field (used by relation graph nodes)
            詞性欄位（關聯圖譜的節點用）
    """

    default_label: str | None = None
    subtitle: str | None = None
    pos: str | None = None

    def field_names(self) -> tuple[str, ...]:
        """Return the field names this spec declares.

        回傳宣告用到的欄位名。

        Returns:
            the declared field names, unset items left out
            欄位名，不含沒宣告的項目
        """
        return tuple(name for name in (self.default_label, self.subtitle, self.pos) if name)


def _lists(value: object) -> object:
    """Turn the tuples in nested data into lists.

    把巢狀資料中的 tuple 轉成 list。
    """
    if isinstance(value, dict):
        return {key: _lists(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_lists(item) for item in value]
    return value
