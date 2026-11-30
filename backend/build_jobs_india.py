"""Build backend/data/jobs.csv from the Naukri (PromptCloud) dataset.

Run from the smart-hire folder:
    python backend/build_jobs_india.py
"""
import re
from pathlib import Path

import pandas as pd

RAW = Path("backend/data/raw/naukri_promptcloud.csv")
SKILLS = Path("backend/data/skills.csv")
OUT = Path("backend/data/jobs.csv")

MAX_JOBS = 8000          # keep the file small and the app fast
OTHER_CITY_SHARE = 0.25  # extra jobs from outside South India, as a share of the South India count

# city name (lowercase, as it may appear) -> display name
SOUTH = {
    "chennai": "Chennai", "madras": "Chennai",
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "bengaluru/bangalore": "Bengaluru",
    "hyderabad": "Hyderabad", "secunderabad": "Hyderabad",
    "coimbatore": "Coimbatore", "kochi": "Kochi", "cochin": "Kochi",
    "thiruvananthapuram": "Thiruvananthapuram", "trivandrum": "Thiruvananthapuram",
    "mysore": "Mysuru", "mysuru": "Mysuru", "madurai": "Madurai",
    "mangalore": "Mangaluru", "mangaluru": "Mangaluru",
    "visakhapatnam": "Visakhapatnam", "vizag": "Visakhapatnam",
    "vijayawada": "Vijayawada", "tiruchirappalli": "Tiruchirappalli", "trichy": "Tiruchirappalli",
    "pondicherry": "Puducherry", "puducherry": "Puducherry",
    "kozhikode": "Kozhikode", "calicut": "Kozhikode", "salem": "Salem",
    "hubli": "Hubballi", "hubballi": "Hubballi", "tirupati": "Tirupati",
    "guntur": "Guntur", "warangal": "Warangal", "thrissur": "Thrissur",
}


def split_cities(raw):
    parts = re.split(r"[,/;|]", str(raw))
    cities, seen = [], set()
    for p in parts:
        p = p.strip()
        if not p:
            continue
        name = SOUTH.get(p.lower(), p.title())
        if name not in seen:
            seen.add(name)
            cities.append(name)
    return cities


def build_skill_matcher():
    sk = pd.read_csv(SKILLS, keep_default_na=False)
    term_to_skill = {}
    for _, r in sk.iterrows():
        for t in [r["skill"]] + [a for a in r["aliases"].split("|") if a]:
            term_to_skill[t.lower()] = r["skill"]
    terms = sorted(term_to_skill, key=len, reverse=True)
    pattern = re.compile(
        r"(?<![a-z0-9+#.])(" + "|".join(re.escape(t) for t in terms) + r")(?![a-z0-9+#])"
    )

    def find(text):
        found = []
        for m in pattern.finditer(text.lower()):
            s = term_to_skill[m.group(1)]
            if s not in found:
                found.append(s)
        return found

    return find


def experience_level(text):
    nums = re.findall(r"\d+", str(text))
    if not nums:
        return "Not listed"
    low = int(nums[0])
    if low < 2:
        return "Entry level"
    if low < 6:
        return "Mid level"
    return "Senior level"


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def main():
    df = pd.read_csv(RAW, encoding="utf-8", encoding_errors="replace", keep_default_na=False)
    print("Rows in Naukri file:", len(df))

    for c in ["Job Title", "Key Skills", "Location", "Role", "Functional Area",
              "Industry", "Job Experience Required"]:
        df[c] = df[c].astype(str).str.strip()
    df = df[(df["Job Title"] != "") & (df["Location"] != "")]
    df = df.drop_duplicates(subset=["Job Title", "Location", "Key Skills"])

    cities = df["Location"].apply(split_cities)
    df = df.assign(cities=cities)
    df = df[df["cities"].apply(len) > 0]
    df["is_south"] = df["cities"].apply(lambda cs: any(c in set(SOUTH.values()) for c in cs))

    south = df[df["is_south"]]
    other = df[~df["is_south"]]
    n_other = int(len(south) * OTHER_CITY_SHARE)
    other = other.sample(n=min(n_other, len(other)), random_state=42)
    df = pd.concat([south, other]).sample(frac=1, random_state=42)
    df = df.head(MAX_JOBS).reset_index(drop=True)
    print("South India jobs kept:", int(df["is_south"].sum()), "| other cities:", int((~df["is_south"]).sum()))

    find_skills = build_skill_matcher()
    rows = []
    for i, r in df.iterrows():
        key_skills = [s.strip() for s in re.split(r"[|,]", r["Key Skills"]) if s.strip()]
        # show the first South Indian city if there is one, else the first city
        south_cities = [c for c in r["cities"] if c in set(SOUTH.values())]
        city = (south_cities or r["cities"])[0]

        description = (
            f"{r['Job Title']}. Role: {r['Role']}. Functional area: {r['Functional Area']}. "
            f"Industry: {r['Industry']}. Experience required: {r['Job Experience Required']}. "
            f"Key skills: {', '.join(key_skills)}."
        )
        skills = find_skills(" ".join(key_skills) + " " + r["Job Title"])

        rows.append({
            "job_id": i + 1,
            "company": "Not listed",
            "job_title": r["Job Title"],
            "job_description": description,
            "location": f"{city}, India",
            "formatted_work_type": "Full-time",
            "job_posting_url": f"https://www.naukri.com/{slug(r['Job Title'])}-jobs-in-{slug(city)}",
            "formatted_experience_level": experience_level(r["Job Experience Required"]),
            "skills_desc": ", ".join(key_skills),
            "skills": ", ".join(skills),
            "is_south": bool(south_cities),
        })

    out = pd.DataFrame(rows)
    out.to_csv(OUT, index=False)
    print("Saved", OUT, "with", len(out), "jobs")
    print("Jobs with at least one recognised skill:", int((out["skills"] != "").sum()))
    print(out[["job_title", "location", "skills"]].head(8).to_string())


if __name__ == "__main__":
    main()