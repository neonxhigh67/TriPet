"""Local preferences. A moved or renamed import keeps its installation ID."""

from dataclasses import asdict, dataclass, field
from pathlib import Path

from .local_packs import DRAGON, STARCAT, WHALE, Pack


def identity(name, source, store):
    if name in (DRAGON, STARCAT, WHALE):
        return "builtin/" + name
    path = source.idle.file() if isinstance(source, Pack) else Path(source)
    root = store.folder / "characters"
    relative = path.relative_to(root) if path.is_relative_to(root) else None
    return "import/" + relative.parts[0] if relative else "other/" + name


def ordered(store, options):
    order = store.get("pets/order", [])
    if not isinstance(order, list) or not order:
        return options
    ranks = {key: i for i, key in enumerate(order) if isinstance(key, str)}
    return dict(sorted(options.items(), key=lambda kv: ranks.get(identity(*kv, store), len(order))))


def move_pet(store, options, start, end):
    keys = [identity(n, s, store) for n, s in options.items()]
    keys.insert(end, keys.pop(start))
    store.set("pets/order", keys)


@dataclass
class Arrangement:
    enabled: bool = False
    keys: list[str] = field(default_factory=list)
    categories: dict[str, str] = field(default_factory=dict)

    @classmethod
    def read(cls, store, uid):
        data = store.get("arrange/" + uid, {})
        if not isinstance(data, dict):
            return cls()
        keys, groups = data.get("keys"), data.get("categories")
        return cls(
            data.get("enabled") is True,
            list(dict.fromkeys(k for k in keys if isinstance(k, str))) if isinstance(keys, list) else [],
            {k: v for k, v in groups.items() if isinstance(v, str) and v.strip()}
            if isinstance(groups, dict)
            else {},
        )

    def save(self, store, uid):
        store.set("arrange/" + uid, asdict(self))

    def missing(self, pack):
        return [k for k in self.keys if k not in pack.clips]

    def replace(self, old, new):
        if new in self.keys:
            raise ValueError("该动作已经在轮播列表中")
        self.keys[self.keys.index(old)] = new
        if old in self.categories:
            self.categories.setdefault(new, self.categories.pop(old))
