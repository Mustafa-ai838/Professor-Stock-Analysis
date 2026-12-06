import sys
import psxdata
import download_history

patched = []
for name, module in list(sys.modules.items()):
    if not name.startswith("psxdata"):
        continue
    for obj in list(vars(module).values()):
        if isinstance(obj, type) and "cache" in obj.__name__.lower():
            for attr, value in list(vars(obj).items()):
                low = attr.lower()
                if callable(value) and not low.startswith("_") and any(w in low for w in ("get", "set", "read", "write", "load", "save", "put")):
                    setattr(obj, attr, lambda *a, **k: None)
                    patched.append(obj.__name__ + "." + attr)

print("Cache band:", sorted(set(patched)) or "KUCH NAHI MILA")
download_history.main()