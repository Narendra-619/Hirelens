"""Seed the local Round 1 demo workspace.

Run from the project root:

    python -m backend.seed

The script is idempotent for demo accounts. It recreates the demo applications
for the ten seeded candidates on every run, but does not delete other users.
"""

import asyncio
import hashlib
import io
import secrets
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from docx import Document
from pypdf import PdfWriter

from backend.config import (
    ATS_HOLD_MIN,
    ATS_SHORTLIST_MIN,
    ATS_STRONG_MATCH_MIN,
    JOB_ROLES,
    ROLE_LABELS,
)
from backend.core.logging import configure_logging, get_logger
from backend.scoring_config import SCORING_CONFIG_VERSION
from backend.db.client import get_supabase
from backend.services.applications import run_analysis
from backend.services.storage import build_resume_storage_path, upload_resume
from backend.utils.parser import parse_resume

ROOT = Path(__file__).resolve().parents[1]
RESUME_DIR = ROOT / "resumes"
CREDENTIALS_PATH = ROOT / "seed_credentials.local.txt"

logger = get_logger(__name__)

ADMIN_EMAIL = "admin@example.com"
RECRUITER_EMAIL = "recruiter@example.com"

CANDIDATES = [
    {
        "code": "C01",
        "name": "Aarav Mehta",
        "email": "candidate01@example.com",
        "role": "AIMLEngineer",
        "kind": "synthetic",
        "filename": "Aarav_Mehta_AI_ML_Engineer.docx",
        "lines": [
            "Aarav Mehta",
            "AI/ML Engineer",
            "aarav.mehta@example.com | +91 98765 43210 | github.com/aaravmehta",
            "Experience",
            "AI/ML Engineer | 2020 - 2024",
            "- Built and deployed NLP and computer vision models with Python, TensorFlow, and PyTorch for production use.",
            "- Performed data preprocessing, model evaluation, and feature engineering across 250,000 records.",
            "Skills",
            "Python, Machine Learning, Deep Learning, Neural Networks, TensorFlow, PyTorch, Natural Language Processing, NLP, Computer Vision, Data Preprocessing, Model Deployment, MLOps, scikit-learn, LLMs, Docker, AWS, Git, Mathematics, Linear Algebra, Calculus, Optimization Techniques",
            "Projects",
            "Real-Time Visual Quality Inspection Platform | TensorFlow, PyTorch, OpenCV, Docker, AWS",
            "- Developed a real-time computer vision platform that detected manufacturing defects across 12 production lines.",
            "- Trained a convolutional neural network on 250,000 labeled images and improved defect detection accuracy to 96.5%.",
            "- Deployed the model as a Docker inference API on AWS and reduced manual inspection time by 65%.",
            "- Automated data preprocessing and model evaluation with scikit-learn and MLflow, achieving 99.2% uptime and sub-200ms latency.",
            "Education",
            "B.Tech in Computer Science",
            "Certifications",
            "Certified Machine Learning Engineer",
            "AWS Certified Machine Learning - Specialty",
        ],
        "target": (88, 95),
    },
    {
        "code": "C02",
        "name": "Priya Nair",
        "email": "candidate02@example.com",
        "role": "DataScienceEngineer",
        "kind": "synthetic",
        "filename": "Priya_Nair_Data_Science_Engineer.docx",
        "lines": [
            "Priya Nair",
            "Data Science Engineer",
            "priya.nair@example.com | +91 98765 43211 | github.com/priyanair",
            "Experience",
            "Data Science Engineer | 2021 - 2024",
            "- Built churn and demand forecasting models with Python, Pandas, NumPy, scikit-learn, and SQL.",
            "Skills",
            "Python, Statistics, Probability, Pandas, NumPy, Data Visualization, Machine Learning, SQL, Data Cleaning, Feature Engineering, Model Evaluation, Jupyter Notebook",
            "Projects",
            "Customer Churn Prediction Platform | Python, Pandas, scikit-learn, SQL, Jupyter Notebook, Docker, AWS",
            "- Developed a churn prediction service on 1.2 million customer records.",
            "- Automated feature engineering and model evaluation with scikit-learn pipelines and Jupyter Notebook.",
            "- Deployed the scoring API with Docker and AWS.",
            "Education",
            "B.Tech in Computer Science",
            "Certifications",
            "Certified Data Analyst",
            "Google Advanced Data Analytics",
        ],
        "target": (84, 88),
    },
    {
        "code": "C03",
        "name": "Rohan Iyer",
        "email": "candidate03@example.com",
        "role": "CloudDevOpsEngineer",
        "kind": "synthetic",
        "filename": "Rohan_Iyer_Cloud_DevOps.docx",
        "lines": [
            "Rohan Iyer",
            "Cloud DevOps Engineer",
            "rohan.iyer@example.com | +91 98765 43212 | github.com/rohaniyer",
            "Experience",
            "Cloud DevOps Engineer | 2021 - 2024",
            "- Automated AWS infrastructure with Terraform and deployed services through GitHub Actions CI/CD pipelines.",
            "- Containerized applications with Docker and ran them on Kubernetes across staging and production.",
            "- Monitored systems with Prometheus and Grafana and wrote automation for routine operations.",
            "Skills",
            "Linux, AWS, Docker, Kubernetes, CI/CD, Terraform, Git, Infrastructure as Code, GitHub Actions, Prometheus, Grafana",
            "Projects",
            "Multi-Environment AWS Platform | Terraform, AWS, Docker, Kubernetes, GitHub Actions, Prometheus",
            "- Provisioned VPC, EKS, and RDS infrastructure with reusable Terraform modules.",
            "- Built a GitHub Actions CI/CD pipeline that deployed containerized services to Kubernetes.",
            "- Added Prometheus and Grafana monitoring with alerting for production workloads.",
            "- Cut manual release steps and reduced deployment time across environments.",
            "Education",
            "B.Tech in Computer Science",
        ],
        "target": (70, 82),
    },
    {
        "code": "C04",
        "name": "Kalyan Barri",
        "email": "candidate04@example.com",
        "role": "FullStackDeveloper",
        "kind": "pdf",
        "path": "Kalyan_Barri_Resume (1).pdf",
        "target": (32, 38),
    },
    {
        "code": "C05",
        "name": "Ninad Mathpati",
        "email": "candidate05@example.com",
        "role": "FullStackDeveloper",
        "kind": "pdf",
        "path": "ethical hackerResume.pdf",
        "target": (35, 41),
    },
    {
        "code": "C06",
        "name": "Juan Jose Carin",
        "email": "candidate06@example.com",
        "role": "Cybersecurity",
        "kind": "pdf",
        "path": "resume_juanjosecarinDS.pdf",
        "target": (35, 42),
    },
    {
        "code": "C07",
        "name": "Meera Joshi",
        "email": "candidate07@example.com",
        "role": "FullStackDeveloper",
        "kind": "synthetic",
        "filename": "Meera_Joshi_Junior_Developer.docx",
        "lines": [
            "Meera Joshi",
            "Aspiring Software Trainee",
            "meera.joshi@example.com | +91 98765 43213 | github.com/meerajoshi",
            "Skills",
            "Communication, Teamwork",
            "- Built simple web pages with HTML, CSS, JavaScript, and React.",
            "Education",
            "B.Tech in Computer Science",
            "Projects",
            "Portfolio Website | HTML, CSS, JavaScript, React",
            "- Built a responsive portfolio website with React and CSS.",
            "- Deployed the site with GitHub Pages.",
        ],
        "target": (53, 59),
    },
    {
        "code": "C08",
        "name": "Kabir Shah",
        "email": "candidate08@example.com",
        "role": "FullStackDeveloper",
        "kind": "synthetic",
        "filename": "Kabir_Shah_Junior_Web_Developer.docx",
        "lines": [
            "Kabir Shah",
            "kabir.shah@example.com | +91 98765 43214 | github.com/kabirshah",
            "Experience",
            "Web Developer Intern | 2023 - 2023",
            "Skills",
            "- Built simple web pages with HTML, CSS, JavaScript, and React.",
            "HTML, Communication",
            "Education",
            "Diploma in Web Development",
            "Projects",
            "Weather Dashboard | HTML, CSS, JavaScript, React",
            "- Built a responsive weather dashboard with a public API.",
            "- Deployed the app with GitHub Pages.",
        ],
        "target": (53, 59),
    },
    {
        "code": "C09",
        "name": "Vikram Singh",
        "email": "candidate09@example.com",
        "role": "CloudDevOpsEngineer",
        "kind": "blank_pdf",
        "filename": "Vikram_Singh_Cloud_DevOps_Scan.pdf",
        "extraction_error": True,
    },
    {
        "code": "C10",
        "name": "Yunlong Jiao",
        "email": "candidate10@example.com",
        "role": "FullStackDeveloper",
        "kind": "pdf",
        "path": "ML scientiistresume.pdf",
        "target": (40, 46),
    },
]

JOB_ROLE_PAYLOAD = [
    {
        "slug": slug,
        "title": config.get("title") or ROLE_LABELS.get(slug, slug),
        "description": config.get("description")
        or f"Entry-level screening role for {ROLE_LABELS.get(slug, slug)}.",
        "skills_required": config["skills_required"],
        "min_experience": config.get("min_experience", 0),
        "education_required": config.get(
            "education_required",
            {"degree": "B.Tech", "branch": ["CSE", "IT"]},
        ),
        "is_active": True,
    }
    for slug, config in JOB_ROLES.items()
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _password() -> str:
    return f"HireLens!{secrets.token_urlsafe(8)}7"


def _make_docx(lines: list[str]) -> bytes:
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _make_blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _load_resume(candidate: dict) -> tuple[bytes, str, str]:
    if candidate["kind"] == "synthetic":
        return (
            _make_docx(candidate["lines"]),
            candidate["filename"],
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    if candidate["kind"] == "blank_pdf":
        return _make_blank_pdf(), candidate["filename"], "application/pdf"

    path = RESUME_DIR / candidate["path"]
    if not path.exists():
        raise FileNotFoundError(f"Missing seed resume: {path}")
    return path.read_bytes(), path.name, "application/pdf"


def _user_list() -> list:
    return get_supabase().auth.admin.list_users()


def _user_id(user) -> str:
    return str(getattr(user, "id", None) or user.get("id"))


def _user_email(user) -> str:
    return str(getattr(user, "email", None) or user.get("email") or "").lower()


def _find_existing_users() -> dict[str, object]:
    return {_user_email(user): user for user in _user_list() if _user_email(user)}


def ensure_user(email: str, password: str, full_name: str, role: str, existing: dict) -> str:
    client = get_supabase()
    user = existing.get(email.lower())
    if user:
        user_id = _user_id(user)
        client.auth.admin.update_user_by_id(
            user_id,
            {
                "password": password,
                "email_confirm": True,
                "user_metadata": {"full_name": full_name},
            },
        )
        print(f"  updated auth user {email}")
    else:
        response = client.auth.admin.create_user(
            {
                "email": email,
                "password": password,
                "email_confirm": True,
                "user_metadata": {"full_name": full_name},
            }
        )
        created = getattr(response, "user", None) or response
        user_id = _user_id(created)
        print(f"  created auth user {email}")

    client.table("profiles").upsert(
        {
            "id": user_id,
            "email": email.lower(),
            "full_name": full_name,
            "role": role,
            "is_active": True,
        },
        on_conflict="id",
    ).execute()
    return user_id


def ensure_job_roles() -> dict[str, dict]:
    client = get_supabase()
    for payload in JOB_ROLE_PAYLOAD:
        client.table("job_roles").upsert(payload, on_conflict="slug").execute()
    rows = client.table("job_roles").select("*").eq("is_active", True).execute().data or []
    return {row["slug"]: row for row in rows}


def _clear_demo_applications(candidate_ids: list[str]) -> None:
    if not candidate_ids:
        return
    get_supabase().table("applications").delete().in_("candidate_id", candidate_ids).execute()


def _insert_application(candidate_id: str, role_id: str) -> str:
    application_id = str(uuid.uuid4())
    get_supabase().table("applications").insert(
        {
            "id": application_id,
            "candidate_id": candidate_id,
            "job_role_id": role_id,
            "decision_status": "Submitted",
            "current_stage": "ATS",
            "current_round_number": 1,
        }
    ).execute()
    return application_id


def _store_resume(
    application_id: str,
    file_bytes: bytes,
    filename: str,
    content_type: str,
    candidate_id: str,
    candidate_name: str,
) -> None:
    uploaded_at = datetime.now(timezone.utc)
    storage_path = build_resume_storage_path(
        candidate_id,
        application_id,
        candidate_name,
        filename,
        uploaded_at,
    )
    upload_resume(storage_path, file_bytes, content_type)
    get_supabase().table("resumes").insert(
        {
            "application_id": application_id,
            "storage_path": storage_path,
            "original_filename": filename,
            "mime_type": content_type,
            "size_bytes": len(file_bytes),
            "sha256": hashlib.sha256(file_bytes).hexdigest(),
            "uploaded_at": uploaded_at.isoformat(),
        }
    ).execute()


def _record_submitted(application_id: str, candidate_id: str, role_title: str, filename: str) -> None:
    get_supabase().table("application_events").insert(
        {
            "application_id": application_id,
            "actor_id": candidate_id,
            "action": "application_submitted",
            "to_status": "Submitted",
            "metadata": {"filename": filename, "role": role_title},
        }
    ).execute()


async def seed_candidate(candidate: dict, profile_id: str, role: dict) -> dict:
    file_bytes, filename, content_type = _load_resume(candidate)
    text = parse_resume(file_bytes, filename)

    application_id = _insert_application(profile_id, role["id"])
    _record_submitted(application_id, profile_id, role["title"], filename)
    _store_resume(
        application_id,
        file_bytes,
        filename,
        content_type,
        profile_id,
        candidate["name"],
    )

    if candidate.get("extraction_error") or len(text.strip()) < 20:
        get_supabase().table("application_events").insert(
            {
                "application_id": application_id,
                "actor_id": profile_id,
                "action": "extraction_failed",
                "metadata": {
                    "filename": filename,
                    "reason": "No readable text found; the PDF appears to be scanned.",
                },
            }
        ).execute()
        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 1,
                "round_type": "ATS",
                "round_status": "Pending",
                "pass_mark": ATS_SHORTLIST_MIN,
                "details": {"note": "Resume text could not be extracted."},
            },
            on_conflict="application_id,round_number",
        ).execute()
        return {
            "code": candidate["code"],
            "name": candidate["name"],
            "email": candidate["email"],
            "role": role["slug"],
            "role_title": role["title"],
            "score": None,
            "target": None,
            "status": "extraction_error",
            "stage": "ATS",
        }

    scores = await run_analysis(
        application_id=application_id,
        text=text,
        role=role,
        filename=filename,
        required_skills=role.get("skills_required") or [],
        actor_id=profile_id,
    )
    return {
        "code": candidate["code"],
        "name": candidate["name"],
        "email": candidate["email"],
        "role": role["slug"],
        "role_title": role["title"],
        "score": scores["ats_score"],
        "target": candidate.get("target"),
        "status": scores["ats_band"],
        "stage": scores["current_stage"],
    }


def verify_schema() -> None:
    try:
        get_supabase().table("profiles").select("id").limit(1).execute()
    except Exception as exc:
        print("\nThe database schema is not available yet.")
        print("Run backend/sql/001_schema.sql in Supabase Dashboard -> SQL Editor, then retry.")
        print(f"Details: {exc}")
        sys.exit(1)


async def main() -> None:
    configure_logging()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    print("HireLens Round 1 seed")
    verify_schema()

    print("\n1. Creating demo accounts")
    existing = {email: user for email, user in _find_existing_users().items()}
    passwords: dict[str, str] = {}

    admin_password = _password()
    recruiter_password = _password()
    admin_id = ensure_user(ADMIN_EMAIL, admin_password, "Avery Admin", "admin", existing)
    recruiter_id = ensure_user(RECRUITER_EMAIL, recruiter_password, "Riley Recruiter", "recruiter", existing)
    passwords[ADMIN_EMAIL] = admin_password
    passwords[RECRUITER_EMAIL] = recruiter_password
    print(f"  admin id: {admin_id}")
    print(f"  recruiter id: {recruiter_id}")

    candidate_ids: dict[str, str] = {}
    for candidate in CANDIDATES:
        password = _password()
        user_id = ensure_user(
            candidate["email"],
            password,
            candidate["name"],
            "candidate",
            existing,
        )
        candidate_ids[candidate["code"]] = user_id
        passwords[candidate["email"]] = password

    print("\n2. Upserting job roles")
    roles = ensure_job_roles()
    print(f"  {len(roles)} active roles")

    print("\n3. Recreating demo applications")
    _clear_demo_applications(list(candidate_ids.values()))

    semaphore = asyncio.Semaphore(3)

    async def run_one(candidate: dict):
        async with semaphore:
            role = roles[candidate["role"]]
            return await seed_candidate(candidate, candidate_ids[candidate["code"]], role)

    results = await asyncio.gather(*(run_one(candidate) for candidate in CANDIDATES))

    print("\nSeed results")
    print(f"{'Code':5} {'Candidate':18} {'Role':24} {'ATS':>6}  {'Target':10} Band")
    for result in results:
        score = "â€”" if result["score"] is None else f"{result['score']:.1f}"
        target = "â€”" if not result["target"] else f"{result['target'][0]}-{result['target'][1]}"
        print(
            f"{result['code']:5} {result['name']:18} {result['role']:24} "
            f"{score:>6}  {target:10} {result['status']:<22}"
        )

    print("\n4. Writing local credentials")
    lines = [
        "HireLens Round 1 demo credentials",
        f"Generated: {_now()}",
        "",
        "Keep this file local. It is gitignored and must not be committed.",
        "",
        "ADMIN",
        f"  {ADMIN_EMAIL} / {admin_password}",
        "",
        "RECRUITER",
        f"  {RECRUITER_EMAIL} / {recruiter_password}",
        "",
        "CANDIDATES",
    ]
    for candidate in CANDIDATES:
        lines.append(
            f"  {candidate['code']}  {candidate['name']:<18} "
            f"{candidate['email']} / {passwords[candidate['email']]}  ({candidate['role']})"
        )
    lines.extend(
        [
            "",
            f"SCREENING BANDS (ATS, advisory; config {SCORING_CONFIG_VERSION})",
            f"  Strong Match: {ATS_STRONG_MATCH_MIN} and above",
            f"  Shortlist Recommended: {ATS_SHORTLIST_MIN} to below {ATS_STRONG_MATCH_MIN}",
            f"  Needs Review: {ATS_HOLD_MIN} to below {ATS_SHORTLIST_MIN}",
            f"  Low Match: below {ATS_HOLD_MIN}",
            f"  Exact {ATS_STRONG_MATCH_MIN} is Strong Match; exact {ATS_SHORTLIST_MIN} is Shortlist Recommended; exact {ATS_HOLD_MIN} is Needs Review.",
            "  ATS never auto-rejects; a recruiter makes the final decision.",
            "  Round 2 quiz pass mark is separate and remains 60.",
            "",
            "SEEDED CASES (sorted by ATS)",
            f"  {'Code':<5} {'Name':<18} {'Email':<30} {'Role':<24} {'ATS':>6}  {'Band':<22} Stage",
        ]
    )
    for result in sorted(results, key=lambda item: (item["score"] is None, -(item["score"] or 0))):
        score = "n/a" if result["score"] is None else f"{result['score']:.2f}"
        lines.append(
            f"  {result['code']:<5} {result['name']:<18} {result['email']:<30} "
            f"{result['role_title']:<24} {score:>6}  {result['status']:<22} {result['stage']}"
        )
    lines.append("")
    CREDENTIALS_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"  wrote {CREDENTIALS_PATH.name}")

    mismatches = [
        result
        for result in results
        if result["target"] and result["score"] is not None
        and not (result["target"][0] <= result["score"] <= result["target"][1])
    ]
    if mismatches:
        print("\nWarnings: some ATS scores are outside their seed targets:")
        for result in mismatches:
            print(f"  {result['code']} {result['name']}: {result['score']} vs {result['target']}")
    else:
        print("\nAll scored candidates are inside their target ranges.")

    print("\nSeed complete. Start the API and frontend, then sign in with the credentials file.")


if __name__ == "__main__":
    asyncio.run(main())

