"""A quick check that every part of Smart Hire works.
Run from the smart-hire folder:   python backend/smoke_test.py
"""
import os
from pathlib import Path

DATA = Path(__file__).parent / "data"
MODELS = Path(__file__).parent / "models"
SAMPLE = next((p for p in (DATA / "sample_resume.pdf", DATA / "sample_resume.docx") if p.exists()), None)

passed = []
state = {}


def check(name, fn):
    try:
        info = fn()
        print(f"PASS  {name}" + (f"\n        {info}" if info else ""))
        passed.append(True)
    except Exception as e:
        print(f"FAIL  {name}\n        {type(e).__name__}: {e}")
        passed.append(False)


def t_files():
    needed = [DATA / "skills.csv", DATA / "roles.csv", MODELS / "role_model.pkl", MODELS / "tfidf.pkl"]
    missing = [p.name for p in needed if not p.exists()]
    if not SAMPLE:
        missing.append("sample_resume.pdf (in backend/data)")
    if missing:
        raise FileNotFoundError("missing: " + ", ".join(missing))
    return "all required files found"


def t_parser():
    from resume_parser import extract_text, extract_skills, SKILL_MAP
    text = extract_text(SAMPLE)
    skills = extract_skills(text)
    assert len(text.split()) > 30, "almost no text was read (scanned PDF?)"
    assert skills, "no skills found in the resume"
    state["text"], state["skills"] = text, skills
    return f"{len(text.split())} words, {len(set(SKILL_MAP.values()))} skills in skills.csv, found: {skills[:10]}"


def t_roles():
    from role_matcher import recommend_roles
    roles = recommend_roles(state["text"])["roles"]
    assert roles, "no roles matched"
    return ", ".join(f"{r['role']} {r['final_score']}%" for r in roles[:3])


def t_jobs():
    import job_matcher as jm
    jobs, _ = jm.load_index()
    south = 100 * jobs["is_south"].mean()
    results = jm.match_jobs(state["text"], top_n=5)
    assert results, "no jobs returned"
    state["jobs"] = results
    lines = [f"mode: {'lite' if jm.LITE else 'full'} | {len(jobs)} jobs in index | {south:.0f}% in South India"]
    lines += [f"{r['match_percent']}%  {r['title']} | {r['location']} | {r['experience_level']}" for r in results[:3]]
    return "\n        ".join(lines)


def t_gap():
    from skill_gap import skill_gap
    g = skill_gap(state["skills"], "Frontend Developer")
    return f"{g['match_percent']}% match, to learn: {[x['skill'] for x in g['you_need_to_learn']]}"


def t_api():
    try:
        from fastapi.testclient import TestClient
    except Exception:
        return "skipped (run: pip install httpx)"
    from main import app
    with open(SAMPLE, "rb") as f:
        r = TestClient(app).post("/analyze", files={"file": (SAMPLE.name, f.read())}, data={"location": "Chennai"})
    assert r.status_code == 200, f"status {r.status_code}: {r.text[:200]}"
    d = r.json()
    return f"status 200, {len(d['skills'])} skills, {len(d['roles'])} roles, {len(d['jobs'])} jobs"


print("Smart Hire smoke test  (mode: " + os.getenv("SMARTHIRE_MODE", "full") + ")\n")
check("1. Required files exist", t_files)
if passed[-1]:
    check("2. Resume reading and skill extraction", t_parser)
if len(passed) == 2 and passed[-1]:
    check("3. Role recommendation", t_roles)
    check("4. Job matching (Indian jobs)", t_jobs)
    check("5. Skill gap", t_gap)
    check("6. Backend API (/analyze)", t_api)
print(f"\n{sum(passed)} of {len(passed)} checks passed.")