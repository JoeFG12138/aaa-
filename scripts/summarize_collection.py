import csv
from collections import Counter


path = r"D:\\AAA课题\\data\\inventory\\tcr_pmhc_all_records.csv"
rows = 0
sources = Counter()
scopes = Counter()
truth = Counter()
binding = Counter()
core = Counter()

with open(path, "r", encoding="utf-8-sig", newline="") as handle:
    reader = csv.DictReader(handle)
    for row in reader:
        rows += 1
        sources[row.get("source_database", "")] += 1
        scopes[row.get("record_scope", "")] += 1
        truth["blank" if not row.get("truth_score", "").strip() else "nonblank"] += 1
        binding[row.get("binding_outcome_as_reported", "").strip().lower()] += 1
        alpha = bool(row.get("tcr_alpha_cdr3", "").strip())
        beta = bool(row.get("tcr_beta_cdr3", "").strip())
        peptide = bool(row.get("peptide", "").strip())
        mhc = bool(row.get("mhc_allele", "").strip())
        core["tcr_any"] += int(alpha or beta)
        core["tcr_alpha_beta_paired"] += int(alpha and beta)
        core["peptide"] += int(peptide)
        core["mhc"] += int(mhc)
        core["tcr_peptide_mhc"] += int((alpha or beta) and peptide and mhc)
        core["alpha_beta_peptide_mhc"] += int(alpha and beta and peptide and mhc)

print("rows", rows)
print("sources", sources)
print("scopes", scopes)
print("truth", truth)
print("binding_top", binding.most_common(15))
print("core", core)
