import json
import sys
sys.stdout.reconfigure(encoding="utf-8")
rows = json.load(open(sys.argv[1], encoding="utf-8"))
print("total", len(rows))
for key in ("point_mutation", "frameshift_mutation", "protein_specific_modification", "noncoding_region_encoded", "canonical_protein_derived"):
    print("\n" + key)
    selected = [r for r in rows if r["marker_counts"].get(key, 0) >= 2 and r["sequence_count"] > 0]
    for r in selected[:50]:
        print(r["candidate_id"], r["pmid"], r["sequence_count"], r["marker_counts"].get(key), r["title"][:140])
