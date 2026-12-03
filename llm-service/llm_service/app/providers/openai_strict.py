"""Turning a JSON Schema into one OpenAI's strict structured outputs accept, and undoing its side effect.

把 JSON Schema 轉成 OpenAI 的 strict 結構化輸出收的形式，以及把這個轉換的副作用還原。

OpenAI's strict mode (``response_format.json_schema.strict = true``) guarantees the answer conforms to the
schema, but only takes a subset of JSON Schema:

- every object lists **all** of its properties in ``required`` and sets ``additionalProperties: false``;
- an optional field is therefore expressed as a required field that may be ``null``;
- ``allOf``, ``not``, ``if`` / ``then`` / ``else``, ``dependentRequired`` and ``dependentSchemas`` are not
  taken, and neither are ``minLength`` / ``maxLength`` and some other type-specific keywords;
- the root must be an object.

:func:`to_strict_schema` makes those changes. The one that reaches the caller is the second: the model answers
``null`` for a field the caller's schema merely calls optional, and a caller that validates with a model whose
optional field is not nullable (``note: str = ""``) would reject that. :func:`drop_added_nulls` removes exactly
those ``null`` values from the answer, so the caller's defaults apply as if the field had been left out.

OpenAI 的 strict 模式（``response_format.json_schema.strict = true``）保證回答符合 schema，但只收 JSON Schema 的
一部分：

- 每個物件都要把**所有**屬性列在 ``required``，並設 ``additionalProperties: false``；
- 所以選填的欄位要寫成「必填、但可以是 ``null``」；
- 不收 ``allOf``、``not``、``if`` / ``then`` / ``else``、``dependentRequired``、``dependentSchemas``，也不收
  ``minLength`` / ``maxLength`` 與另外幾個型別專屬的關鍵字；
- 最上層必須是物件。

:func:`to_strict_schema` 做這些改動。會影響到呼叫端的是第二點：呼叫端的 schema 只說某個欄位是選填，模型卻回答
``null``；呼叫端如果用「選填但不可為 null」的模型驗證（``note: str = ""``），就會拒絕這個回答。
:func:`drop_added_nulls` 把回答裡這一類的 ``null`` 拿掉，呼叫端的預設值就會照「沒有這個欄位」生效。

Source for the subset: OpenAI's structured outputs guide, "Supported schemas" (read 2026-12-03).

這個子集的依據：OpenAI 結構化輸出指南的「Supported schemas」一節（2026-12-03 查閱）。
"""

from __future__ import annotations

from typing import Any

#: The keywords strict mode takes as they are.
#: strict 模式原樣接受的關鍵字。
_KEPT_KEYWORDS: frozenset[str] = frozenset(
    {
        "type",
        "description",
        "title",
        "enum",
        "const",
        # 字串、數值與陣列的限制裡，strict 模式收的那幾個
        # The string, number and array constraints strict mode takes.
        "pattern",
        "multipleOf",
        "maximum",
        "exclusiveMaximum",
        "minimum",
        "exclusiveMinimum",
        "minItems",
        "maxItems",
    }
)

#: The string formats strict mode takes.
#: strict 模式收的字串格式。
_KEPT_FORMATS: frozenset[str] = frozenset(
    {"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"}
)

#: Keywords with no equivalent in strict mode; a schema that uses one cannot be made strict.
#: strict 模式裡沒有對應寫法的關鍵字；用到它們的 schema 沒辦法轉成 strict。
_UNSUPPORTED_KEYWORDS: frozenset[str] = frozenset(
    {"not", "if", "then", "else", "dependentRequired", "dependentSchemas", "patternProperties", "$ref"}
)


class NotStrictable(ValueError):
    """The schema uses something strict mode has no way to express.

    這份 schema 用到 strict 模式沒辦法表達的東西。
    """


def to_strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a flattened JSON Schema in the form OpenAI's strict mode takes.

    回傳一份已展平的 JSON Schema 的複本，改成 OpenAI 的 strict 模式收的形式。

    Every object gets ``additionalProperties: false`` and lists all its properties as required; a property that
    was optional becomes nullable. ``oneOf`` becomes ``anyOf``; an ``allOf`` with one member is replaced by that
    member. Keywords strict mode does not take but that only narrow the value (``minLength``, ``default``, an
    unknown ``format``, …) are moved into the description, so the model still reads them.

    每個物件都補上 ``additionalProperties: false``、把所有屬性列為必填；原本選填的屬性變成可為 null。``oneOf`` 改成
    ``anyOf``；只有一個成員的 ``allOf`` 換成那個成員。strict 模式不收、但只是進一步限制值的關鍵字（``minLength``、
    ``default``、不認得的 ``format``…）移到說明文字裡，模型還是讀得到。

    Args:
        schema: the schema, with every ``$ref`` already inlined
            schema，裡面的 ``$ref`` 都已經展開

    Returns:
        the strict schema; the argument is not modified
        strict 的 schema；不會改到傳進來的那一份

    Raises:
        NotStrictable: if the root is not an object, an object takes arbitrary keys, or the schema uses
            ``allOf`` with several members, ``not``, ``if`` or a similar keyword
            若最上層不是物件、某個物件接受任意的鍵，或 schema 用到多個成員的 ``allOf``、``not``、``if`` 之類的
            關鍵字
    """
    if schema.get("type") != "object":
        raise NotStrictable("最上層必須是 object")
    return _strict(schema, "根")


def _strict(node: Any, where: str) -> dict[str, Any]:
    """Convert one schema node (see :func:`to_strict_schema`).

    轉換一個 schema 節點（見 :func:`to_strict_schema`）。
    """
    if not isinstance(node, dict):
        raise NotStrictable(f"{where} 不是 schema 物件")
    node = dict(node)

    members = node.pop("allOf", None)
    if members is not None:
        if not isinstance(members, list) or len(members) != 1 or not isinstance(members[0], dict):
            raise NotStrictable(f"{where} 用了多個成員的 allOf")
        # Pydantic 替帶說明的巢狀模型產生的就是單一成員的 allOf：把成員併進來，外層的說明優先
        # Pydantic emits a one-member allOf for a nested model with a description; the outer keys win.
        node = {**members[0], **node}

    unsupported = sorted(_UNSUPPORTED_KEYWORDS & set(node))
    if unsupported:
        raise NotStrictable(f"{where} 用了 strict 模式不支援的 {'、'.join(unsupported)}")

    result: dict[str, Any] = {}
    leftovers: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("properties", "required", "additionalProperties", "items", "anyOf", "oneOf", "format"):
            continue
        (result if key in _KEPT_KEYWORDS else leftovers)[key] = value

    variants = node.get("anyOf", node.get("oneOf"))
    if variants is not None:
        if not isinstance(variants, list) or not variants:
            raise NotStrictable(f"{where} 的 anyOf 不是非空陣列")
        result["anyOf"] = [_strict(variant, f"{where} 的 anyOf[{index}]") for index, variant in enumerate(variants)]

    text_format = node.get("format")
    if text_format is not None:
        (result if text_format in _KEPT_FORMATS else leftovers)["format"] = text_format

    types = node.get("type")
    if types == "object" or "properties" in node:
        extra = node.get("additionalProperties")
        if isinstance(extra, dict) or extra is True or ("properties" not in node and extra is not False):
            raise NotStrictable(f"{where} 是接受任意鍵的物件")
        properties = node.get("properties") or {}
        if not isinstance(properties, dict):
            raise NotStrictable(f"{where} 的 properties 不是物件")
        required = node.get("required") if isinstance(node.get("required"), list) else []
        converted: dict[str, Any] = {}
        for name, child in properties.items():
            strict_child = _strict(child, f"{where}.{name}")
            converted[name] = strict_child if name in required else _nullable(strict_child)
        result["properties"] = converted
        result["required"] = list(properties)
        result["additionalProperties"] = False
    if "items" in node:
        result["items"] = _strict(node["items"], f"{where} 的 items")

    if leftovers:
        # 不收的限制移到說明文字：模型多半會照做，但沒有保證
        # Constraints strict mode does not take go into the description; the model usually follows them.
        note = "{" + ", ".join(f"{key}: {value}" for key, value in leftovers.items()) + "}"
        description = result.get("description")
        result["description"] = f"{description}\n\n{note}" if description else note
    return result


def _nullable(node: dict[str, Any]) -> dict[str, Any]:
    """Return the node changed so that it also accepts ``null``.

    回傳改成「也接受 ``null``」的節點。
    """
    if allows_null(node):
        return node
    if "anyOf" in node:
        return {**node, "anyOf": [*node["anyOf"], {"type": "null"}]}
    types = node.get("type")
    if "const" in node or types is None:
        return {"anyOf": [node, {"type": "null"}]}
    changed = {**node, "type": [*types, "null"] if isinstance(types, list) else [types, "null"]}
    if isinstance(node.get("enum"), list):
        changed["enum"] = [*node["enum"], None]
    return changed


def allows_null(node: Any) -> bool:
    """Return whether a schema node accepts ``null`` by itself.

    回傳一個 schema 節點本身接不接受 ``null``。

    Args:
        node: the schema node
            schema 節點

    Returns:
        ``True`` if its type is or includes ``null``, its enum or const holds ``None``, or one of its ``anyOf`` /
        ``oneOf`` members accepts ``null``
        型別是或包含 ``null``、enum 或 const 含 ``None``，或 ``anyOf`` / ``oneOf`` 的某個成員接受 ``null`` 時為
        ``True``
    """
    if not isinstance(node, dict):
        return False
    types = node.get("type")
    if types == "null" or (isinstance(types, list) and "null" in types):
        return True
    if isinstance(node.get("enum"), list) and None in node["enum"]:
        return True
    if "const" in node and node["const"] is None:
        return True
    for key in ("anyOf", "oneOf"):
        if isinstance(node.get(key), list) and any(allows_null(member) for member in node[key]):
            return True
    members = node.get("allOf")
    return isinstance(members, list) and len(members) == 1 and allows_null(members[0])


def _merge_single_all_of(schema: dict[str, Any]) -> dict[str, Any]:
    """Fold a one-member ``allOf`` into the node, the node's own keys winning.

    把單一成員的 ``allOf`` 併進節點；節點自己的鍵優先。
    """
    members = schema.get("allOf")
    if isinstance(members, list) and len(members) == 1 and isinstance(members[0], dict):
        return {**members[0], **{key: value for key, value in schema.items() if key != "allOf"}}
    return schema


def drop_added_nulls(data: Any, schema: Any) -> Any:
    """Remove from an answer the ``null`` values that exist only because strict mode made optional fields nullable.

    把回答裡「只因為 strict 模式把選填欄位改成可為 null 才出現」的 ``null`` 拿掉。

    A key is removed when its value is ``None``, the caller's schema does not list it as required, and the
    caller's schema does not itself allow ``null`` for it. Nested objects and arrays are walked along
    ``properties`` and ``items``. Under ``anyOf`` / ``oneOf`` the walk continues only when exactly one member
    matches the value's shape (one object member for an object, one array member for an array), which covers the
    common ``Model | None``; otherwise the value is left as it is, because which member it follows cannot be told.

    一個鍵在這三個條件都成立時被拿掉：值是 ``None``、呼叫端的 schema 沒有把它列為必填、而且呼叫端的 schema 本身不
    允許它是 ``null``。巢狀的物件與陣列沿著 ``properties`` 與 ``items`` 往下走。遇到 ``anyOf``／``oneOf`` 時，只有
    剛好一個成員符合值的形狀（物件對物件成員、陣列對陣列成員）才繼續往下走，這涵蓋了最常見的 ``Model | None``；
    其他情況原樣保留，因為分不出它對應的是哪一個成員。

    Args:
        data: the parsed answer; it is modified in place
            解析過的回答；會直接修改
        schema: the caller's schema (flattened, before :func:`to_strict_schema`)
            呼叫端的 schema（已展平、還沒經過 :func:`to_strict_schema`）

    Returns:
        ``data``
        ``data``
    """
    if not isinstance(schema, dict):
        return data
    schema = _merge_single_all_of(schema)
    if not isinstance(data, (dict, list)):
        return data
    variants = schema.get("anyOf", schema.get("oneOf"))
    if isinstance(variants, list) and "properties" not in schema and "items" not in schema:
        shaped = [
            member
            for member in map(_merge_single_all_of, (v for v in variants if isinstance(v, dict)))
            if (isinstance(data, dict) and (member.get("type") == "object" or "properties" in member))
            or (isinstance(data, list) and (member.get("type") == "array" or "items" in member))
        ]
        if len(shaped) == 1:
            return drop_added_nulls(data, shaped[0])
        return data
    if isinstance(data, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            required = schema.get("required") if isinstance(schema.get("required"), list) else []
            for name, child in properties.items():
                if name not in data:
                    continue
                if data[name] is None and name not in required and not allows_null(child):
                    del data[name]
                else:
                    drop_added_nulls(data[name], child)
    elif isinstance(data, list) and "items" in schema:
        for item in data:
            drop_added_nulls(item, schema["items"])
    return data
