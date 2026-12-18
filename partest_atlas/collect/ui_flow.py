"""Связи «интерфейс → API» → артефакт `ui.flow`.

Идея. Во время UI-прогона мы и так кликаем по настоящему интерфейсу. Достаточно
подслушать две вещи — что сделал пользователь и какие запросы после этого ушли — и
связь «кнопка → эндпоинт» перестаёт быть ручной картой.

**Связь — эвристика, и она названа эвристикой.** Запрос относится к последнему действию,
если случился в пределах окна. У связи есть `confidence`: `direct`, если запрос ушёл
сразу, и `window`, если попал в хвост окна. Прятать эту разницу нельзя — карту читают как
факт, и связь, угаданная по времени, обязана выглядеть иначе, чем измеренная.

Нормализация обязательна. Строки таблиц и дни календаря получают идентификатор записи в
`data-testid`; без схлопывания каждая строка каждого прогона становится отдельным узлом,
и карта распухает до нечитаемости за неделю.

Здесь — ядро: нормализация и привязка. Инжект слушателя в страницу — тонкий слой сверху,
он зависит от браузерного драйвера, а правила связывания от него не зависят.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlsplit

KIND = "ui.flow"

def base_nodeid(nodeid: str) -> str:
    """Базовый тест без параметров последнего сегмента pytest nodeid.

    ``variant`` сохраняет исходный nodeid целиком, а это поле связывает его с результатом,
    где параметры могут быть вынесены отдельно. Скобки в имени файла не трогаем, а `::`
    внутри параметра не считаем границей сегмента.
    """
    text = nodeid or ""
    head, sep, _ = text.partition("::")
    start = text.find("[", len(head) + 2) if sep else -1
    return text[:start] if start >= 0 and text.endswith("]") else text

#: Окно атрибуции по умолчанию: столько ждём запроса после действия.
DEFAULT_WINDOW_MS = 2500

#: До этой границы связь считается прямой, дальше — попавшей в хвост окна.
DIRECT_MS = 600

_ID_RE = re.compile(r"/\d+(?=/|$)")
_UUID_RE = re.compile(
    r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=/|$)", re.I
)

#: ISO-дату раньше идентификатора: иначе `day-2026-09-04` станет `day-2026-09-{id}`.
#: Lookahead ловит и хвост (`row-42`), и середину (`row-42-select`).
_TESTID_DATE_RE = re.compile(r"-\d{4}-\d{2}-\d{2}(?=-|$)")
_TESTID_ID_RE = re.compile(r"[-_]\d+(?=-|$)")


def norm_testid(testid: Optional[str]) -> Optional[str]:
    """Схлопывает динамический хвост: `task-row-32142` → `task-row-{id}`."""
    if not testid:
        return testid
    testid = _TESTID_DATE_RE.sub("-{date}", testid)
    return _TESTID_ID_RE.sub("-{id}", testid)


def norm_path(url: str) -> str:
    """`/api/v1/clients/42?x=1` → `/api/v1/clients/{id}`."""
    path = urlsplit(url or "").path.rstrip("/")
    path = _UUID_RE.sub("/{id}", path)
    return _ID_RE.sub("/{id}", path)


#: Имена плейсхолдеров в пути экрана: `{orderId}` и `{id}` — один и тот же.
_PLACEHOLDER_RE = re.compile(r"\{[^}]*\}")

#: Число (в том числе отрицательное — тесты «несуществующего ресурса» ходят в `/…/-1`)
#: или uuid сегментом пути экрана.
_SCREEN_ID_RE = re.compile(
    r"/(?:-?\d+|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?=/|$)"
)


def norm_screen(screen: Optional[str]) -> str:
    """Экран к общему виду: `#/orders/42?tab=1` → `/#/orders/{id}`.

    Рекордер пишет `location.hash || location.pathname`, и без нормализации каждый
    заказ становился отдельным экраном, как строки таблиц до :func:`norm_testid`. Ведущий
    `/` перед `#`, запрос `?…` отрезан, числа и uuid — `{id}`, имена плейсхолдеров —
    `{id}`. Корень `/` остаётся `/`; пустая строка — «экран неизвестен».
    """
    text = (screen or "").strip()
    if not text:
        return ""
    if text.startswith("#"):
        text = "/" + text
    text = text.split("?", 1)[0]
    text = _PLACEHOLDER_RE.sub("{id}", text.rstrip("/")) or "/"
    return _SCREEN_ID_RE.sub("/{id}", text)


def confidence_for(gap_ms: float) -> str:
    """Насколько связи можно верить. Два значения, а не флаг: «сразу» и «в окне» —
    разные утверждения, и читающему надо их различать."""
    return "direct" if gap_ms <= DIRECT_MS else "window"


def attribute(
    actions: Sequence[Mapping[str, Any]],
    calls: Sequence[Mapping[str, Any]],
    *,
    window_ms: int = DEFAULT_WINDOW_MS,
    ignore_url: Sequence[str] = (),
    ignore_control: Sequence[str] = (),
    nodeid: str = "",
    run: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Связать запросы с действиями. Действия и запросы — с отметками `ts` в миллисекундах.

    Запрос относится к **последнему предшествующему** действию. Запрос без действия перед
    ним не относится ни к чему и выбрасывается: приписать его первому попавшемуся
    действию значило бы выдумать связь.

    *nodeid* — полный pytest nodeid текущего варианта. В связь попадают базовый ``nodeid``
    без параметров и исходный ``variant``; *run* — метка :func:`artifacts.run_label`.
    Все три поля необязательны: прежние вызовы и документы без них остаются годными.
    """
    ordered = sorted(
        (a for a in actions if not _ignored(a.get("control") or a.get("text") or "", ignore_control)),
        key=lambda a: a.get("ts", 0),
    )
    out: List[Dict[str, Any]] = []
    for call in sorted(calls, key=lambda c: c.get("ts", 0)):
        url = str(call.get("url") or "")
        if _ignored(url, ignore_url):
            continue
        ts = call.get("ts", 0)
        previous = [a for a in ordered if a.get("ts", 0) <= ts]
        if not previous:
            continue
        action = previous[-1]
        gap = ts - action.get("ts", 0)
        if gap > window_ms:
            continue
        link = {
            "screen": norm_screen(action.get("screen")),
            "control": norm_testid(action.get("control")),
            "action": action.get("type") or "click",
            "method": str(call.get("method") or "GET").upper(),
            "path": norm_path(url),
            "status": call.get("status"),
            "gapMs": int(gap),
            "confidence": confidence_for(gap),
        }
        if nodeid:
            link["nodeid"] = base_nodeid(nodeid)
            link["variant"] = nodeid
        if run is not None:
            link["run"] = dict(run)
        out.append(link)
    return out


def _ignored(value: str, patterns: Sequence[str]) -> bool:
    return any(p and p in value for p in patterns)


def _run_key(run: Any) -> str:
    """Стабильный хешируемый ключ необязательной метки прогона."""
    return json.dumps(run, sort_keys=True, ensure_ascii=False, default=str)


def merge(links: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Схлопнуть повторы, сохранив счётчик и **худшую** достоверность.

    Худшую, а не лучшую: если та же связь один раз наблюдалась прямо, а десять раз — по
    окну, честно сказать, что она в основном угадана. Выбрать лучшую значило бы
    повысить доверие к связи одним удачным наблюдением.

    ``nodeid``, ``variant`` и ``run`` входят в ключ: одинаковые клики разных вариантов
    или прогонов не превращаются в одно наблюдение. У старых записей этих ключей нет,
    и они по-прежнему схлопываются по пятёрке «экран, элемент, действие, метод, путь».
    """
    buckets: Dict[tuple, Dict[str, Any]] = {}
    for link in links:
        # Экран — нормализованный и здесь: связи, собранные не через `attribute`, иначе
        # разошлись бы на `#/orders/1` и `#/orders/2`.
        key = (norm_screen(link.get("screen")), link.get("control"), link.get("action"),
               link.get("method"), link.get("path"), link.get("nodeid"), link.get("variant"),
               _run_key(link.get("run")))
        row = buckets.get(key)
        if row is None:
            row = {
                "screen": key[0], "control": key[1], "action": key[2],
                "method": key[3], "path": key[4],
                "count": 0, "confidence": "direct",
            }
            for field in ("nodeid", "variant", "run"):
                if field in link:
                    value = link[field]
                    row[field] = dict(value) if field == "run" and isinstance(value, Mapping) else value
            buckets[key] = row
        row["count"] += 1
        if link.get("confidence") == "window":
            row["confidence"] = "window"
    return sorted(
        buckets.values(),
        key=lambda r: (r["screen"] or "", r["control"] or "", r["path"],
                       str(r.get("nodeid") or ""), str(r.get("variant") or ""), _run_key(r.get("run"))),
    )


def build(links: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    rows = merge(links)
    return {
        "links": rows,
        "stats": {
            "links": len(rows),
            "screens": len({r["screen"] for r in rows if r["screen"]}),
            "endpoints": len({(r["method"], r["path"]) for r in rows}),
            "direct": sum(1 for r in rows if r["confidence"] == "direct"),
        },
    }


#: Слушатель, инжектируемый в страницу. Ставится на фазе capture и через
#: `add_init_script`, поэтому переживает переходы и перезагрузки: иначе после первого же
#: перехода записывать было бы нечего, а выглядело бы это как «пользователь ничего не
#: делал».
RECORDER_JS = r"""
(() => {
  if (window.__atlasFlow) return;
  const buf = [];
  window.__atlasFlow = { take() { const out = buf.slice(); buf.length = 0; return out; } };
  const label = (el) => {
    if (!el || !el.closest) return null;
    const host = el.closest('[data-testid],button,a,[role="button"],[role="tab"],'
      + 'input,select,textarea,label');
    if (!host) return null;
    const text = (host.innerText || host.value || host.getAttribute('aria-label') || '')
      .trim().replace(/\s+/g, ' ').slice(0, 60);
    return {
      control: host.getAttribute('data-testid') || null,
      role: host.getAttribute('role') || host.tagName.toLowerCase(),
      text: text || null,
    };
  };
  const push = (type, el) => {
    const t = label(el);
    if (!t) return;
    buf.push({ type, ts: Date.now(), screen: location.hash || location.pathname, ...t });
  };
  document.addEventListener('click', (e) => push('click', e.target), true);
  document.addEventListener('change', (e) => push('change', e.target), true);
  document.addEventListener('submit', (e) => push('submit', e.target), true);
})();
"""


class Recorder:
    """Пишет действия и запросы одной страницы. Тонкий слой: правила связывания — выше.

    Ни одна ошибка страницы не должна ронять прогон: сбор карты не то, ради чего проект
    гоняет UI-тесты. Ошибку drain перехватывает pytest-плагин и отменяет запись неполного
    артефакта; молча выдать такой снимок за полный нельзя.
    """

    def __init__(self, *, window_ms: int = DEFAULT_WINDOW_MS,
                 ignore_url: Sequence[str] = (), ignore_control: Sequence[str] = (),
                 nodeid: str = "", run: Optional[Mapping[str, Any]] = None) -> None:
        self.window_ms = window_ms
        self.ignore_url = list(ignore_url)
        self.ignore_control = list(ignore_control)
        self.nodeid = nodeid
        self.run = dict(run) if run is not None else None
        self.actions: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []

    def attach(self, page: Any) -> "Recorder":
        page.add_init_script(RECORDER_JS)
        try:
            # Страница уже открыта — доинжектим вручную, иначе слушатель появится
            # только после следующего перехода.
            page.evaluate(RECORDER_JS)
        except Exception:
            pass
        page.on("response", self._on_response)
        return self

    def _on_response(self, response: Any) -> None:
        import time as _time

        # Действия забираем по ходу, пока страница жива: иначе при её закрытии
        # между последним ответом и teardown накопленные вызовы теряли бы смысл.
        try:
            self.pull_actions(response.request.frame.page)
        except Exception:
            pass
        try:
            request = response.request
            self.calls.append(
                {
                    "ts": _time.time() * 1000,
                    "url": request.url,
                    "method": request.method,
                    "status": response.status,
                }
            )
        except Exception:
            pass

    def pull_actions(self, page: Any) -> None:
        found = page.evaluate("window.__atlasFlow && window.__atlasFlow.take()")
        for action in found or []:
            self.actions.append(action)

    def drain(self, page: Any) -> List[Dict[str, Any]]:
        """Собрать связи и очистить буферы.

        Закрытая страница не отменяет уже накопленные действия: `_on_response`
        забрал их заранее. Любая другая ошибка чтения по-прежнему видна плагину.
        """
        try:
            self.pull_actions(page)
        except Exception as exc:
            if type(exc).__name__ != "TargetClosedError":
                raise
        links = attribute(
            self.actions, self.calls,
            window_ms=self.window_ms,
            ignore_url=self.ignore_url,
            ignore_control=self.ignore_control,
            nodeid=self.nodeid,
            run=self.run,
        )
        self.actions.clear()
        self.calls.clear()
        return links
