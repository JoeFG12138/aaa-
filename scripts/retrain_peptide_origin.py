import json
import sys

sys.path.insert(0, r"D:\AAA课题\gui")
import agent_backend

before = agent_backend.get_peptide_origin_classifier_status()
result = agent_backend.train_peptide_origin_classifier()
after = agent_backend.get_peptide_origin_classifier_status()
print(json.dumps({"before": before, "training": result, "after": after}, ensure_ascii=False, indent=2))
