import os
import re
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from scipy import sparse

from resume_parser import extract_skills

DATA_DIR = Path(__file__).parent / "data"
JOBS_DIR = DATA_DIR / "india_jobs"           # put your Kaggle CSV files here

# "full" = smart meaning-based matching (needs about 1.5 GB of memory)  -> for your own computer
# "lite" = word-based matching (tiny memory)                            -> for free hosting
LITE = os.getenv("SMARTHIRE_MODE", "full").strip().lower() == "lite"
INDEX_FILE = DATA_DIR / ("jobs_index_lite.pkl" if LITE else "jobs_index.pkl")                  # saved job table
VECTORS_FILE = DATA_DIR / ("job_vectors_lite.npz" if LITE else "job_embeddings.npy")           # saved job numbers
TFIDF_FILE = DATA_DIR / "jobs_tfidf_lite.pkl"                                                  # lite mode only

MODEL_NAME = "all-MiniLM-L6-v2"
_model = None

# ---------- Settings you can tune ----------
MAX_JOBS = 8000                    # keep the index small and fast
MIN_SKILLS_PER_JOB = 2             # keep only jobs that mention at least 2 skills from skills.csv
SOUTH_BOOST = 0.10                 # extra ranking score for jobs in South India
FRESHER_PENALTY_PER_YEAR = 0.06    # ranking penalty per year of required experience above 1 (max 0.30)
LITE_SCALE = 0.5                   # lite mode: word-similarity that counts as a "perfect" match
SOURCE_LABEL = "Indian job dataset (Kaggle)"

# ---------- South India ----------
# Every spelling -> one standard name
CITY_ALIASES = {
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru",
    "hyderabad": "Hyderabad", "secunderabad": "Hyderabad",
    "chennai": "Chennai", "madras": "Chennai",
    "coimbatore": "Coimbatore", "madurai": "Madurai", "salem": "Salem",
    "tiruchirappalli": "Tiruchirappalli", "trichy": "Tiruchirappalli",
    "tirunelveli": "Tirunelveli", "hosur": "Hosur", "vellore": "Vellore",
    "kochi": "Kochi", "cochin": "Kochi", "ernakulam": "Kochi",
    "thiruvananthapuram": "Thiruvananthapuram", "trivandrum": "Thiruvananthapuram",
    "kozhikode": "Kozhikode", "calicut": "Kozhikode",
    "mysuru": "Mysuru", "mysore": "Mysuru",
    "mangaluru": "Mangaluru", "mangalore": "Mangaluru",
    "hubballi": "Hubballi", "hubli": "Hubballi",
    "visakhapatnam": "Visakhapatnam", "vizag": "Visakhapatnam",
    "vijayawada": "Vijayawada", "tirupati": "Tirupati", "guntur": "Guntur",
    "puducherry": "Puducherry", "pondicherry": "Puducherry",
}
SOUTH_STATES = ["tamil nadu", "karnataka", "kerala", "telangana", "andhra pradesh"]
_SOUTH_RE = re.compile(r"\b(" + "|".join(sorted(list(CITY_ALIASES) + SOUTH_STATES, key=len, reverse=True)) + r")\b")
# Name used in a Naukri search web address
NAUKRI_CITY = {"Bengaluru": "bangalore"}


def is_south(location):
    return bool(_SOUTH_RE.search(str(location).lower()))


def primary_city(location):
    m = re.search(_SOUTH_RE, str(location).lower())
    if m and m.group(1) in CITY_ALIASES:
        return CITY_ALIASES[m.group(1)]
    first = re.split(r"[,/;|]", str(location))[0].strip()
    return first


def city_matches(location, typed):
    typed = typed.lower().strip()
    canonical = CITY_ALIASES.get(typed)
    names = {a for a, c in CITY_ALIASES.items() if c == canonical} if canonical else {typed}
    loc = str(location).lower()
    return any(n and n in loc for n in names)


def naukri_link(title, location):
    """The saved datasets have no job links, so we link to a Naukri search for that role."""
    words = re.sub(r"[^a-z0-9 ]", " ", title.lower()).split()[:4]
    slug = "-".join(words)
    if not slug:
        return ""
    city = primary_city(location)
    city_slug = NAUKRI_CITY.get(city, re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-"))
    return f"https://www.naukri.com/{slug}-jobs-in-{city_slug}" if city_slug else f"https://www.naukri.com/{slug}-jobs"


def min_years(text):
    """'3 - 8 yrs' -> 3.0 ; '0-1 Yrs' -> 0.0 ; nothing found -> NaN"""
    m = re.search(r"(\d+)\s*(?:-|\u2013|to)\s*\d+", str(text)) or re.search(r"(\d+)\s*\+?\s*(?:yrs|yr|years)", str(text), re.I)
    return float(m.group(1)) if m else np.nan


def get_model():
    """Load the embedding model only once (it is slow to load). Full mode only."""
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(MODEL_NAME)
    return _model


def job_text(title, skills, description):
    """The text that represents one job."""
    return f"{title}. Skills: {', '.join(skills)}. {description[:800]}"


# ---------- 1. Read the Kaggle CSV files (column names are detected automatically) ----------
COLUMN_CANDIDATES = {
    "title":       ["jobtitle", "job_title", "job title", "title", "job_role", "job role", "role"],
    "company":     ["company", "companyname", "company_name", "company name"],
    "location":    ["joblocation_address", "job_location", "job location", "location", "city", "address"],
    "description": ["jobdescription", "job_description", "job description", "description",
                    "skills/description", "skills_description"],
    "skills":      ["skills", "key skills", "keyskills", "key_skills", "tags"],
    "experience":  ["experience", "job experience", "job experience required", "job_experience",
                    "experience_required"],
    "url":         ["url", "link", "job_url", "joburl", "jobposturl", "job_posting_url"],
}


def _read_csv(path):
    for enc in ("utf-8", "latin-1"):
        try:
            return pd.read_csv(path, encoding=enc, on_bad_lines="skip", low_memory=False)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Could not read {path.name}")


def _plain(text):
    text = re.sub(r"<[^>]+>", " ", str(text))
    text = re.sub(r"send me jobs like this", " ", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def load_raw_jobs():
    files = sorted(JOBS_DIR.glob("*.csv"))
    if not files:
        raise FileNotFoundError(f"No CSV files found in {JOBS_DIR}. Put your Kaggle job CSV files there.")
    frames = []
    for f in files:
        df = _read_csv(f)
        cols = {c.strip().lower(): c for c in df.columns}
        use = {k: next((cols[n] for n in names if n in cols), None) for k, names in COLUMN_CANDIDATES.items()}
        print(f"\n{f.name}: {len(df)} rows")
        print("   columns used:", {k: v for k, v in use.items() if v})
        if not use["title"]:
            print("   SKIPPED: no job title column found. Columns are:", list(df.columns))
            continue

        def col(key, default=""):
            return df[use[key]].fillna(default).astype(str) if use[key] else pd.Series(default, index=df.index)

        frames.append(pd.DataFrame({
            "job_title": col("title").map(_plain),
            "company": col("company", "Company not listed").map(_plain),
            "location": col("location").map(_plain),
            "job_description": (col("description") + " " + col("skills")).map(_plain),
            "experience": col("experience").map(_plain),
            "job_posting_url": col("url"),
        }))
    if not frames:
        raise ValueError("None of the CSV files could be used. See the messages above.")
    all_jobs = pd.concat(frames, ignore_index=True)
    all_jobs = all_jobs[all_jobs["job_title"] != ""]
    key = (all_jobs["job_title"] + "|" + all_jobs["company"] + "|" + all_jobs["location"]).str.lower()
    return all_jobs[~key.duplicated()].reset_index(drop=True)


# ---------- 2. Build the job index (run ONCE, and again whenever data or skills.csv change) ----------
def build_job_index():
    df = load_raw_jobs()
    print("\nJobs after removing duplicates:", len(df))

    print("Finding skills in each job...")
    df["job_skills"] = (df["job_title"] + " " + df["job_description"]).apply(extract_skills)
    df = df[df["job_skills"].str.len() >= MIN_SKILLS_PER_JOB].reset_index(drop=True)
    print("Jobs with at least", MIN_SKILLS_PER_JOB, "known skills:", len(df))

    df["is_south"] = df["location"].apply(is_south)
    df["min_exp"] = df["experience"].apply(min_years)

    if len(df) > MAX_JOBS:                      # keep South India jobs first
        south = df[df["is_south"]]
        other = df[~df["is_south"]]
        if len(south) >= MAX_JOBS:
            df = south.sample(MAX_JOBS, random_state=42)
        else:
            df = pd.concat([south, other.sample(MAX_JOBS - len(south), random_state=42)])
        df = df.reset_index(drop=True)

    print(f"\nJobs kept: {len(df)}  |  in South India: {int(df['is_south'].sum())} "
          f"({100 * df['is_south'].mean():.0f}%)")
    print("Top cities:", df["location"].map(primary_city).value_counts().head(8).to_dict())

    texts = [job_text(t, s, d) for t, s, d in zip(df["job_title"], df["job_skills"], df["job_description"])]
    if LITE:
        from sklearn.feature_extraction.text import TfidfVectorizer
        print("\nLite mode: building word vectors...")
        vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), max_features=30000,
                              sublinear_tf=True, min_df=2)
        sparse.save_npz(VECTORS_FILE, vec.fit_transform(texts))
        joblib.dump(vec, TFIDF_FILE)
    else:
        print("\nCreating embeddings (a few minutes)...")
        embs = get_model().encode(texts, batch_size=32, show_progress_bar=True, normalize_embeddings=True)
        np.save(VECTORS_FILE, embs)

    df.drop(columns=["job_description"]).to_pickle(INDEX_FILE)     # descriptions are not needed after this
    print("Done! Saved the job index (" + ("lite" if LITE else "full") + " mode).")


# ---------- 3. Load the saved index ----------
_jobs = None
_vectors = None
_tfidf = None


def load_index():
    global _jobs, _vectors, _tfidf
    if _jobs is None:
        if not INDEX_FILE.exists():
            raise FileNotFoundError("Job index not found. Run:  python backend/job_matcher.py build"
                                    + ("  (lite mode)" if LITE else ""))
        _jobs = pd.read_pickle(INDEX_FILE)
        if LITE:
            _vectors = sparse.load_npz(VECTORS_FILE).tocsr()
            _tfidf = joblib.load(TFIDF_FILE)
        else:
            _vectors = np.load(VECTORS_FILE)
    return _jobs, _vectors


# ---------- 4. Score and rank jobs ----------
def _rank(resume_text, resume_skills, jobs, job_embs, top_n):
    # The skills go FIRST (the full-mode model reads only about the first 200 words)
    query = "Skills: " + ", ".join(resume_skills) + ". " + resume_text[:1000]
    if LITE:
        cos = (job_embs @ _tfidf.transform([query]).T).toarray().ravel()
        meaning = np.clip(cos / LITE_SCALE, 0, 1)                         # word similarity, 0 to 1
    else:
        resume_emb = get_model().encode(query, normalize_embeddings=True)
        meaning = np.clip((job_embs @ resume_emb - 0.15) / 0.45, 0, 1)    # similarity of meaning, 0 to 1

    resume_set = set(resume_skills)
    base, have_list, learn_list = [], [], []
    for i, job_skills in enumerate(jobs["job_skills"]):
        job_set = set(job_skills)
        have = job_set & resume_set
        have_list.append(sorted(have))
        learn_list.append(sorted(job_set - resume_set))
        # 60% meaning + 40% skill overlap
        base.append(0.6 * meaning[i] + 0.4 * len(have) / len(job_set) if job_set else meaning[i])
    base = np.array(base)

    # Ranking only (not shown to the student): prefer South India and beginner-friendly jobs
    min_exp = jobs["min_exp"].fillna(0).to_numpy()
    penalty = np.minimum(0.30, FRESHER_PENALTY_PER_YEAR * np.maximum(0, min_exp - 1))
    ranking = base + SOUTH_BOOST * jobs["is_south"].to_numpy() - penalty

    results = []
    for i in np.argsort(ranking)[::-1][:top_n]:
        row = jobs.iloc[i]
        url = str(row["job_posting_url"]).strip()
        has_link = url.startswith(("http://", "https://"))
        results.append({
            "title": row["job_title"],
            "company": row["company"],
            "location": row["location"] or "India",
            "work_type": "",
            "experience_level": ("Experience: " + row["experience"]) if row["experience"] else "Not listed",
            "url": url if has_link else naukri_link(row["job_title"], row["location"]),
            "link_text": "View and apply →" if has_link else "Find similar jobs on Naukri →",
            "source": SOURCE_LABEL,
            "match_percent": int(round(base[i] * 100)),
            "skills_you_have": have_list[i],
            "skills_to_learn": learn_list[i],
        })
    return results


def city_job_count(city):
    jobs, _ = load_index()
    return int(jobs["location"].apply(lambda loc: city_matches(loc, city)).sum())


def match_jobs(resume_text, top_n=10, city=""):
    jobs, job_embs = load_index()
    city = city.strip()
    if city:
        mask = jobs["location"].apply(lambda loc: city_matches(loc, city)).to_numpy()
        if mask.sum() >= 3:                       # otherwise ignore the city and search everywhere
            jobs, job_embs = jobs[mask], job_embs[mask]
    return _rank(resume_text, extract_skills(resume_text), jobs, job_embs, top_n)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        build_job_index()
    else:
        print("Run:  python backend/job_matcher.py build")