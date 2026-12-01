import json
from pathlib import Path
from cleantool.catalog import YELLOW_RULES
from cleantool.p2 import allowlist_hash, rule_fingerprint
ids = ["YELLOW-CHROME-AI-1","YELLOW-CHROME-AI-2","YELLOW-CHROME-AI-3","YELLOW-VSCODE-CACHEDDATA"]
by = {r.id: r for r in YELLOW_RULES}
entries=[]
for rid in ids:
    r=by[rid]
    chrome = rid.startswith("YELLOW-CHROME")
    entries.append({
        "rule_id": rid,
        "action_class": "yellow_app_cache",
        "rule_fingerprint": rule_fingerprint(r),
        "requires_closed": ["chrome.exe"] if chrome else ["Code.exe"],
        "note": "Chrome 端侧 AI 模型缓存；关闭 Chrome 后隔离，删除后可能重新下载" if chrome else "VS Code CachedData；关闭 VS Code 后隔离",
    })
payload={
  "schema":"cleantool.p3.yellow_allowlist.v1",
  "version":"p3-yellow-1",
  "policy_id":"p3-yellow-cache",
  "policy_version":"1",
  "rules_version":"p1.1-catalog-1",
  "rules_hash":"sha256:2f00c93a1acabb8771d56599a87cdaa2f4dacec8ba430f22160631de46dab3d1",
  "entries":entries,
}
payload["allowlist_hash"]=allowlist_hash(payload)
Path("release/p3_yellow_allowlist.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(payload["allowlist_hash"])