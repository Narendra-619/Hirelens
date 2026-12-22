from __future__ import annotations

import re
from datetime import datetime

from backend.config import JOB_ROLES, ROLE_LABELS
from backend.scoring_config import (
    COMPONENT_WEIGHTS,
    OVERALL_WEIGHTS,
    PREFERRED_SKILL_BONUS_MAX,
    SCORING_CONFIG_VERSION,
    classify_ats_band,
)

SKILL_ALIASES = {
    "nlp": "Natural Language Processing",
    "natural language processing": "Natural Language Processing",
    "ml": "Machine Learning",
    "machine learning": "Machine Learning",
    "oop": "Object Oriented Programming",
    "object oriented programming": "Object Oriented Programming",
    "rest api": "REST APIs",
    "rest apis": "REST APIs",
    "restful api": "REST APIs",
    "restful apis": "REST APIs",
    "restful web services": "REST APIs",
    "siem tools": "SIEM",
    "siem": "SIEM",
    "nodejs": "Node.js",
    "node": "Node.js",
    "expressjs": "Express.js",
    "express": "Express.js",
    "nextjs": "Next.js",
    "next": "Next.js",
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "powerbi": "Power BI",
    "power bi": "Power BI",
    "scikit learn": "scikit-learn",
    "sklearn": "scikit-learn",
    "ci cd": "CI/CD",
    "cd ci": "CI/CD",
}

SKILL_VARIANTS = {
    "REST APIs": ["REST API", "REST APIs", "RESTful API", "RESTful APIs", "RESTful Web Services"],
    "Node.js": ["Node.js", "NodeJS", "Node"],
    "Express.js": ["Express.js", "ExpressJS", "Express"],
    "Next.js": ["Next.js", "NextJS"],
    "PostgreSQL": ["PostgreSQL", "Postgres"],
    "Power BI": ["Power BI", "PowerBI"],
    "scikit-learn": ["scikit-learn", "scikit learn", "sklearn"],
    "CI/CD": ["CI/CD", "CI CD", "continuous integration", "continuous delivery"],
    "Natural Language Processing": ["Natural Language Processing", "NLP"],
    "Object Oriented Programming": ["Object Oriented Programming", "OOP"],
    "Intrusion Detection Systems": ["Intrusion Detection Systems", "IDS"],
    "SIEM": ["SIEM", "SIEM Tools"],
    "Deployment": ["Deployment", "Deployed", "Deploy", "Release"],
    "Authentication": ["Authentication", "Authenticated", "JWT", "OAuth", "Auth"],
    "Authorization": ["Authorization", "Authorized", "RBAC", "Permissions"],
    "Core Java": ["Core Java", "Java"],
    "SQL": ["SQL", "MySQL", "PostgreSQL", "SQLite"],
    "Unit Testing": ["Unit Testing", "Unit Tests", "JUnit", "Test Coverage"],
    "Vulnerability Assessment": ["Vulnerability Assessment", "Vulnerability Scan", "Vulnerability Scanning"],
    "Penetration Testing": ["Penetration Testing", "Pen Test", "Pentest"],
    "Firewalls": ["Firewalls", "Firewall"],
    "Model Evaluation": ["Model Evaluation", "Evaluated Models", "Model Metrics"],
    "Model Deployment": ["Model Deployment", "Model Serving", "Deployed Model"],
    "Data Cleaning": ["Data Cleaning", "Cleaned Data", "Data Quality"],
    "Data Preprocessing": ["Data Preprocessing", "Preprocessed Data", "Data Preparation"],
    "Data Visualization": ["Data Visualization", "Power BI", "Tableau", "Matplotlib", "Seaborn"],
}

GENERIC_SKILLS = [
    "AWS",
    "Azure",
    "Docker",
    "Kubernetes",
    "C++",
    "Java",
    "Python",
    "SQL",
    "Git",
    "React",
    "Node.js",
    "Express.js",
    "MongoDB",
    "PostgreSQL",
    "JavaScript",
    "HTML",
    "CSS",
    "TypeScript",
    "Linux",
    "Shell",
    "Agile",
    "Scrum",
    "Django",
    "Flask",
    "Spring",
    "Angular",
    "Vue.js",
    "Core Java",
    "J2EE",
    "Hibernate",
    "PyTorch",
    "TensorFlow",
    "Pandas",
    "NumPy",
    "scikit-learn",
    "GitHub",
    "Jenkins",
    "Kafka",
    "Redis",
    "GraphQL",
    "Tailwind CSS",
    "Bootstrap",
]

SECTION_PATTERNS = {
    "summary": r"^(?:professional\s+)?(?:summary|profile|objective|about\s+me)\b",
    "skills": r"^(?:technical\s+|core\s+|key\s+)?(?:skills|technologies|competencies|tech\s+stack)\b",
    "experience": r"^(?:work\s+|professional\s+|employment\s+|relevant\s+)?(?:experience|history|employment)\b",
    "education": r"^(?:education|academic|qualifications)\b",
    "projects": r"^(?:projects?|personal\s+projects?|academic\s+projects?)\b",
    "certifications": r"^(?:certifications?|licenses?|courses?|training)\b",
    "awards": r"^(?:awards?|honors?|achievements?|publications?)\b",
}

TITLE_TERMS = (
    "engineer",
    "developer",
    "analyst",
    "intern",
    "consultant",
    "specialist",
    "architect",
    "scientist",
    "administrator",
    "manager",
    "lead",
    "trainee",
)

ACTION_TERMS = [
    "developed",
    "implemented",
    "deployed",
    "optimized",
    "automated",
    "built",
    "designed",
    "launched",
    "improved",
    "reduced",
    "increased",
    "led",
    "achieved",
    "saved",
    "accelerated",
    "migrated",
    "scaled",
]

COMPLEXITY_TERMS = [
    "api",
    "database",
    "authentication",
    "authorization",
    "deployment",
    "docker",
    "kubernetes",
    "microservice",
    "microservices",
    "real-time",
    "distributed",
    "caching",
    "queue",
    "ci/cd",
    "cloud",
    "architecture",
    "optimization",
    "scalable",
    "security",
    "pipeline",
]

FIELD_PATTERNS = {
    "computer science": r"\b(?:computer science|computer engineering|cs|cse)\b",
    "information technology": r"\b(?:information technology|information systems)\b",
    "software engineering": r"\b(?:software engineering)\b",
    "data science": r"\b(?:data science|data analytics)\b",
    "artificial intelligence": r"\b(?:artificial intelligence|ai)\b",
    "machine learning": r"\b(?:machine learning|ml)\b",
    "cybersecurity": r"\b(?:cybersecurity|cyber security|information security)\b",
    "statistics": r"\b(?:statistics|statistical)\b",
    "mathematics": r"\b(?:mathematics|maths|math)\b",
    "electronics": r"\b(?:electronics|electrical)\b",
    "mechanical": r"\b(?:mechanical)\b",
    "civil": r"\b(?:civil)\b",
}

FIELD_ALIASES = {
    "cse": "computer science",
    "cs": "computer science",
    "computer engineering": "computer science",
    "it": "information technology",
    "information systems": "information technology",
    "ai": "artificial intelligence",
    "ml": "machine learning",
    "cyber security": "cybersecurity",
    "information security": "cybersecurity",
    "maths": "mathematics",
    "math": "mathematics",
}

DEGREE_RANK = {
    "unknown": 0,
    "diploma": 2,
    "bachelor": 3,
    "master": 4,
    "phd": 5,
}

STOPWORDS = {
    "and",
    "the",
    "with",
    "for",
    "from",
    "that",
    "this",
    "into",
    "using",
    "work",
    "role",
    "team",
    "teams",
    "entry",
    "level",
    "build",
    "develop",
    "support",
    "perform",
    "monitor",
    "document",
    "design",
    "create",
    "maintain",
    "communicate",
    "findings",
    "systems",
    "applications",
    "services",
    "code",
}


def _canonical_skill(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(value or "").strip())
    if not cleaned:
        return ""
    return SKILL_ALIASES.get(cleaned.lower(), cleaned)


def _dedupe_skills(items) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items or []:
        canonical = _canonical_skill(item)
        key = canonical.lower()
        if canonical and key not in seen:
            seen.add(key)
            result.append(canonical)
    return result


def _as_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _canonical_field(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(value or "").strip().lower())
    return FIELD_ALIASES.get(cleaned, cleaned)


def _skill_variants(skill: str) -> list[str]:
    return SKILL_VARIANTS.get(skill, [skill])


def _skill_in_text(skill: str, text: str) -> bool:
    haystack = text or ""
    for variant in _skill_variants(skill):
        pattern = rf"(?i)(?<!\w){re.escape(variant)}(?!\w)"
        if re.search(pattern, haystack):
            return True
    return False


def _skill_snippet(skill: str, text: str, width: int = 150) -> str:
    for variant in _skill_variants(skill):
        match = re.search(rf"(?i)(?<!\w){re.escape(variant)}(?!\w)", text or "")
        if not match:
            continue
        start = max(0, match.start() - width // 2)
        end = min(len(text), match.end() + width // 2)
        snippet = re.sub(r"\s+", " ", text[start:end]).strip()
        return snippet
    return ""


def _tokens(value: str) -> set[str]:
    words = re.findall(r"[a-zA-Z][a-zA-Z+#.]{2,}", (value or "").lower())
    return {
        word.strip(".")
        for word in words
        if len(word) >= 3 and word not in STOPWORDS
    }


def _parse_month(token: str) -> int | None:
    months = {
        "jan": 1,
        "january": 1,
        "feb": 2,
        "february": 2,
        "mar": 3,
        "march": 3,
        "apr": 4,
        "april": 4,
        "may": 5,
        "jun": 6,
        "june": 6,
        "jul": 7,
        "july": 7,
        "aug": 8,
        "august": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "oct": 10,
        "october": 10,
        "nov": 11,
        "november": 11,
        "dec": 12,
        "december": 12,
    }
    cleaned = (token or "").lower().strip(" .,")
    if cleaned in months:
        return months[cleaned]
    if re.fullmatch(r"\d{1,2}", cleaned):
        return max(1, min(12, int(cleaned)))
    return None


def _date_parts(token: str, is_end: bool = False) -> tuple[int, int]:
    now = datetime.now()
    cleaned = (token or "").strip().lower()
    if cleaned in {"present", "current", "now", "ongoing"}:
        return now.year, now.month

    year_match = re.search(r"(?:19|20)\d{2}", cleaned)
    if not year_match:
        return (now.year, now.month) if is_end else (now.year, 1)
    year = int(year_match.group(0))

    month_match = re.search(r"[a-z]{3,9}", cleaned)
    month = _parse_month(month_match.group(0)) if month_match else None
    numeric_month = re.search(r"\b(\d{1,2})[/-](?:19|20)\d{2}\b", cleaned)
    if month is None and numeric_month:
        month = int(numeric_month.group(1))

    if month is None:
        return year, 12 if is_end else 1
    return year, month


def _months_between(start: str, end: str) -> int:
    start_year, start_month = _date_parts(start)
    end_year, end_month = _date_parts(end, is_end=True)
    months = (end_year - start_year) * 12 + (end_month - start_month)
    if months <= 0:
        return 3 if start_year == end_year else 6
    return min(months, 120)


def _split_sections(text: str) -> dict:
    sections = {
        "header": [],
        "summary": [],
        "skills": [],
        "experience": [],
        "education": [],
        "projects": [],
        "certifications": [],
        "awards": [],
        "other": [],
    }
    current = "header"
    full = text or ""

    for raw_line in full.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        heading = line.lstrip("-•* ").strip()
        lowered = re.sub(r"[^a-z0-9+#./ ]+", " ", heading.lower())
        lowered = re.sub(r"\s+", " ", lowered).strip()
        matched_section = None
        remainder = ""
        if len(heading) <= 80 and lowered:
            for section, pattern in SECTION_PATTERNS.items():
                if re.match(pattern, lowered):
                    matched_section = section
                    if ":" in heading:
                        remainder = heading.split(":", 1)[1].strip()
                    break

        if matched_section:
            current = matched_section
            if remainder:
                sections[current].append(remainder)
            continue

        sections[current].append(line)

    joined = {key: "\n".join(value).strip() for key, value in sections.items()}
    joined["full"] = full
    return joined


def normalize_role_requirements(raw_role) -> dict:
    if isinstance(raw_role, str):
        base = dict(JOB_ROLES.get(raw_role, {}))
        base.setdefault("slug", raw_role)
        base.setdefault("title", ROLE_LABELS.get(raw_role, raw_role))
        role = base
    else:
        role = dict(raw_role or {})

    slug = role.get("slug") or role.get("title") or ""
    base = dict(JOB_ROLES.get(slug, {}))
    for key, value in base.items():
        if role.get(key) in (None, "", [], {}):
            role[key] = value

    description = str(role.get("description") or "")
    if description:
        preferred_line = re.search(
            r"preferred\s+skills?\s*[:\-]\s*(.+)", description, re.I
        )
        if preferred_line:
            parsed = [
                item.strip(" .")
                for item in re.split(r"[,;]", preferred_line.group(1))
                if item.strip(" .")
            ]
            if parsed:
                role["preferred_skills"] = parsed
        responsibilities_line = re.search(
            r"responsibilities\s*[:\-]\s*(.+)", description, re.I
        )
        if responsibilities_line:
            parsed = [
                item.strip(" .")
                for item in re.split(r"[;|]", responsibilities_line.group(1))
                if item.strip(" .")
            ]
            if parsed:
                role["responsibilities"] = parsed
        if role.get("min_experience") in (None, ""):
            min_exp_line = re.search(
                r"minimum\s+experience\s*[:\-]\s*(\d+(?:\.\d+)?)", description, re.I
            )
            if min_exp_line:
                role["min_experience"] = float(min_exp_line.group(1))
        if not role.get("employment_type"):
            employment_line = re.search(
                r"employment\s+type\s*[:\-]\s*([a-z\- ]+)", description, re.I
            )
            if employment_line:
                role["employment_type"] = employment_line.group(1).strip()

    required = _dedupe_skills(role.get("skills_required") or [])
    preferred = [
        skill
        for skill in _dedupe_skills(role.get("preferred_skills") or [])
        if skill.lower() not in {item.lower() for item in required}
    ]

    education = role.get("education_required") or {}
    if isinstance(education, str):
        education = {"degree": education}
    if "levels" not in education:
        degree_text = str(education.get("degree") or "").lower()
        if "phd" in degree_text or "doctor" in degree_text:
            level = "phd"
        elif any(token in degree_text for token in ("m.tech", "mtech", "master", "m.sc", "msc", "mba", "mca")):
            level = "master"
        elif any(token in degree_text for token in ("b.tech", "btech", "b.e", "bachelor", "b.sc", "bsc", "bca")):
            level = "bachelor"
        elif "diploma" in degree_text:
            level = "diploma"
        else:
            level = "bachelor"
        education["levels"] = [level]
    if "fields" not in education:
        branch = education.get("branch") or education.get("branches") or []
        if isinstance(branch, str):
            branch = [branch]
        education["fields"] = [_canonical_field(item) for item in branch]
    education["levels"] = [str(item).lower() for item in education.get("levels", [])]
    education["fields"] = [_canonical_field(item) for item in education.get("fields", [])]
    role["education_required"] = education

    role["slug"] = slug
    role["title"] = role.get("title") or ROLE_LABELS.get(slug, slug or "Role")
    role["skills_required"] = required
    role["preferred_skills"] = preferred
    role["responsibilities"] = [str(item) for item in _as_list(role.get("responsibilities"))]
    role["min_experience"] = float(role.get("min_experience") or 0)
    role["job_domain"] = role.get("job_domain") or "general"
    role["employment_type"] = role.get("employment_type") or (
        "entry" if role["min_experience"] <= 0 else "experienced"
    )
    return role


class StructuralExtractor:
    def __init__(self, text: str, filename: str, role: dict):
        self.text = text or ""
        self.filename = filename or ""
        self.role = role
        self.sections = _split_sections(self.text)
        self.text_lower = self.text.lower()

    def extract(self) -> dict:
        skills = self._extract_skills()
        experience = self._extract_experience()
        education = self._extract_education()
        projects = self._extract_projects()
        ats = self._extract_ats_quality(skills, experience)
        return {
            "skills": skills,
            "experience": experience,
            "education": education,
            "projects": projects,
            "ats_quality": ats,
        }

    def _all_known_skills(self) -> list[str]:
        return _dedupe_skills(
            list(self.role.get("skills_required") or [])
            + list(self.role.get("preferred_skills") or [])
            + GENERIC_SKILLS
        )

    def _extract_skills(self) -> list[dict]:
        results = []
        section_order = (
            "experience",
            "projects",
            "skills",
            "summary",
            "header",
            "education",
            "certifications",
            "other",
        )

        for skill in self._all_known_skills():
            contexts = []
            snippets = []
            for section in section_order:
                section_text = self.sections.get(section, "")
                if section_text and _skill_in_text(skill, section_text):
                    contexts.append(section)
                    snippet = _skill_snippet(skill, section_text)
                    if snippet and snippet not in snippets:
                        snippets.append(snippet)

            if not contexts:
                continue

            if "experience" in contexts or "projects" in contexts:
                level = 0.8
                level_name = "demonstrated"
                evidence_text = (
                    self.sections.get("experience", "")
                    + " "
                    + self.sections.get("projects", "")
                ).lower()
                metric_near = bool(
                    re.search(r"\b\d+(?:\.\d+)?\s*(?:%|percent|x|k|m|ms|users|requests|records|\$)", evidence_text)
                )
                action_near = any(term in evidence_text for term in ACTION_TERMS)
                if metric_near or action_near:
                    level = 1.0
                    level_name = "quantified" if metric_near else "demonstrated"
            elif "summary" in contexts or "header" in contexts:
                level = 0.6
                level_name = "contextual"
            else:
                level = 0.4
                level_name = "listed"

            confidence = min(0.98, 0.5 + 0.12 * len(contexts) + (0.08 if level >= 0.8 else 0))
            results.append(
                {
                    "name": skill,
                    "contexts": contexts,
                    "evidence_level": level,
                    "evidence": level_name,
                    "evidence_text": snippets[0] if snippets else "",
                    "confidence": round(confidence, 2),
                }
            )

        return results

    def _extract_experience(self) -> dict:
        text = self.sections.get("experience", "")
        range_pattern = re.compile(
            r"((?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*\d{2,4}|\d{1,2}[/-]\d{4}|\d{4})"
            r"\s*(?:-|–|—|to)\s*"
            r"((?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*\d{2,4}|\d{1,2}[/-]\d{4}|\d{4}|present|current|now|ongoing)",
            re.I,
        )
        ranges = list(range_pattern.finditer(text))
        total_months = sum(_months_between(match.group(1), match.group(2)) for match in ranges)

        if not ranges:
            explicit_years = [
                float(value)
                for value in re.findall(r"(\d+(?:\.\d+)?)\+?\s*(?:years?|yrs?)", text, re.I)
            ]
            if explicit_years:
                total_months = int(max(explicit_years) * 12)

        titles = []
        for line in text.splitlines():
            cleaned = line.strip().lstrip("-•* ").strip()
            lowered = cleaned.lower()
            if (
                cleaned
                and len(cleaned) <= 90
                and any(term in lowered for term in TITLE_TERMS)
                and not lowered.startswith(("developed", "built", "implemented", "responsible", "worked"))
            ):
                if cleaned not in titles:
                    titles.append(cleaned)

        required = self.role.get("skills_required") or []
        preferred = self.role.get("preferred_skills") or []
        used = [
            skill
            for skill in required + preferred
            if _skill_in_text(skill, text)
        ]

        role_source = " ".join([text] + titles)
        target_tokens = _tokens(
            " ".join([self.role.get("title", "")] + list(self.role.get("responsibilities") or []))
        )
        candidate_tokens = _tokens(role_source)
        overlap = len(target_tokens & candidate_tokens)
        if overlap >= 2:
            relevance = 1.0
        elif overlap == 1:
            relevance = 0.8
        elif used:
            relevance = 0.65
        elif any(term in text.lower() for term in TITLE_TERMS):
            relevance = 0.4
        else:
            relevance = 0.25

        return {
            "total_years": round(total_months / 12, 1),
            "total_months": total_months,
            "roles": [
                {
                    "title": title,
                    "skills_used": used,
                    "duration_months": round(total_months / len(titles), 1) if titles else total_months,
                }
                for title in titles
            ],
            "titles": titles,
            "skills_used": used,
            "role_relevance": relevance,
            "has_experience": bool(total_months or titles),
        }

    def _extract_education(self) -> dict:
        text = self.sections.get("education", "") or self.sections.get("header", "")
        raw_search_text = f"{text}\n{self.sections.get('full', '')}"
        search_text = raw_search_text.lower()

        degree_level = "unknown"
        degree_line = "Unknown"
        for level, pattern in (
            ("phd", r"\b(?:ph\.?d|doctorate)\b"),
            ("master", r"\b(?:m\.?tech|mtech|m\.?e\.?|master(?:'s)?|m\.?sc|msc|mba|mca|m\.?s\.?)\b"),
            ("bachelor", r"\b(?:b\.?tech|btech|b\.?e\.?|bachelor(?:'s)?|b\.?sc|bsc|bca|b\.?s\.?)\b"),
            ("diploma", r"\b(?:diploma|associate(?:'s)?)\b"),
        ):
            if re.search(pattern, search_text, re.I):
                degree_level = level
                break

        for line in text.splitlines():
            cleaned = line.strip()
            if not cleaned:
                continue
            lowered = cleaned.lower()
            if any(
                token in lowered
                for token in (
                    "b.tech",
                    "btech",
                    "b.e",
                    "bachelor",
                    "b.sc",
                    "bsc",
                    "bca",
                    "m.tech",
                    "mtech",
                    "master",
                    "m.sc",
                    "msc",
                    "mba",
                    "mca",
                    "diploma",
                    "ph.d",
                    "phd",
                    "doctorate",
                )
            ):
                degree_line = cleaned[:160]
                break

        fields = [
            field
            for field, pattern in FIELD_PATTERNS.items()
            if re.search(pattern, search_text, re.I)
        ]
        if (
            "information technology" not in fields
            and re.search(r"\bIT\b", raw_search_text)
        ):
            fields.append("information technology")

        certification_text = "\n".join(
            [self.sections.get("certifications", ""), self.sections.get("awards", "")]
        )
        certifications = []
        for line in certification_text.splitlines():
            cleaned = line.strip().lstrip("-•* ").strip()
            if cleaned and len(cleaned) <= 140 and cleaned not in certifications:
                certifications.append(cleaned)
        if not certifications:
            for line in self.sections.get("full", "").splitlines():
                cleaned = line.strip()
                if "certif" in cleaned.lower() and len(cleaned) <= 140 and cleaned not in certifications:
                    certifications.append(cleaned)

        role_terms = set(
            _tokens(
                " ".join(
                    [self.role.get("title", "")]
                    + list(self.role.get("skills_required") or [])
                    + list(self.role.get("preferred_skills") or [])
                )
            )
        )
        relevant_certifications = [
            cert
            for cert in certifications
            if any(term in cert.lower() for term in role_terms)
            or any(_skill_in_text(skill, cert) for skill in self.role.get("skills_required") or [])
        ]

        additional = []
        for line in f"{self.sections.get('awards', '')}\n{self.sections.get('education', '')}".splitlines():
            cleaned = line.strip().lstrip("-•* ").strip()
            if not cleaned:
                continue
            if re.search(
                r"\b(?:honou?rs?|award|scholarship|publication|paper|gpa|coursework|leadership|volunteer)\b",
                cleaned,
                re.I,
            ):
                if cleaned not in additional:
                    additional.append(cleaned[:140])

        return {
            "degree_level": degree_level,
            "degree": degree_line,
            "fields": fields,
            "certifications": certifications,
            "relevant_certifications": relevant_certifications,
            "additional_qualifications": additional,
        }

    def _extract_projects(self) -> list[dict]:
        project_text = self.sections.get("projects", "")
        if not project_text:
            return []

        blocks = []
        current = None
        for raw_line in project_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            is_bullet = line[:1] in {"-", "*", "•"}
            cleaned = line.lstrip("-•* ").strip()
            starts_with_action = any(
                cleaned.lower().startswith(term) for term in ACTION_TERMS
            )
            is_title = (
                not is_bullet
                and not starts_with_action
                and len(cleaned) <= 100
                and not cleaned.endswith(".")
                and (current is None or current["lines"])
            )
            if is_title:
                if current:
                    blocks.append(current)
                current = {"title": cleaned, "lines": []}
            else:
                if current is None:
                    current = {"title": "Project", "lines": []}
                current["lines"].append(cleaned)
        if current:
            blocks.append(current)

        projects = []
        known_skills = self._all_known_skills()
        for block in blocks:
            title = block["title"] or "Project"
            body = "\n".join(block["lines"])
            project_text_value = f"{title}\n{body}"
            technologies = [
                skill for skill in known_skills if _skill_in_text(skill, project_text_value)
            ]
            metrics = re.findall(
                r"\b\d[\d,]*(?:\.\d+)?\s*(?:%|percent|x|k|m|ms|s|users|requests|records|hours|days|weeks|months|years|rs|inr|usd|\$)",
                project_text_value,
                re.I,
            )
            impact_terms = [term for term in ACTION_TERMS if term in project_text_value.lower()]
            complexity_terms = [
                term for term in COMPLEXITY_TERMS if term in project_text_value.lower()
            ]
            projects.append(
                {
                    "title": title[:140],
                    "description": re.sub(r"\s+", " ", f"{title}. {body}").strip()[:700],
                    "technologies": technologies,
                    "metrics": metrics,
                    "impact_terms": impact_terms,
                    "complexity_terms": complexity_terms,
                }
            )
        return projects

    def _extract_ats_quality(self, skills: list[dict], experience: dict) -> dict:
        full = self.text
        word_count = len(re.findall(r"\b[\w+#.-]+\b", full))
        replacement_chars = full.count("\ufffd")
        control_chars = len(re.findall(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", full))
        bad_ratio = (replacement_chars + control_chars) / max(len(full), 1)

        if word_count >= 150 and bad_ratio < 0.01:
            readability = 1.0
        elif word_count >= 50 and bad_ratio < 0.03:
            readability = 0.8
        elif word_count >= 20:
            readability = 0.5
        else:
            readability = 0.2

        required_sections = ["skills", "experience", "education", "projects"]
        sections_found = [
            name for name in required_sections if self.sections.get(name, "").strip()
        ]
        missing_sections = [
            name for name in required_sections if name not in sections_found
        ]
        sections_ratio = len(sections_found) / len(required_sections)

        keywords = _dedupe_skills(
            list(self.role.get("skills_required") or [])
            + list(self.role.get("preferred_skills") or [])
        )
        keyword_hits = [skill for skill in keywords if _skill_in_text(skill, full)]
        keyword_coverage = len(keyword_hits) / len(keywords) if keywords else 0.0

        alpha_chars = [ch for ch in full if ch.isalpha()]
        ascii_alpha = sum(1 for ch in alpha_chars if "a" <= ch.lower() <= "z")
        ascii_alpha_ratio = ascii_alpha / max(len(alpha_chars), 1)
        english_markers = {
            "the", "and", "with", "for", "in", "to", "of", "on", "is", "at",
            "as", "by", "from", "an", "experience", "skills", "education",
            "project", "projects", "work", "built", "developed", "software",
        }
        lower_tokens = re.findall(r"[a-z]+", full.lower())
        english_marker_hits = sum(1 for tok in lower_tokens if tok in english_markers)
        likely_english = True
        language_warning = ""
        if word_count >= 12 and (
            ascii_alpha_ratio < 0.55
            or (ascii_alpha_ratio >= 0.55 and len(lower_tokens) >= 12 and english_marker_hits < 2)
        ):
            likely_english = False
            language_warning = (
                "Resume text does not appear to be primarily in English; "
                "automated English keyword/section scoring may underestimate the candidate."
            )

        has_email = bool(re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", full))
        has_phone = bool(re.search(r"(?:\+?\d[\d\s().-]{7,}\d)", full))
        has_link = bool(re.search(r"(?:linkedin\.com|github\.com|gitlab\.com)", full, re.I))
        contact_score = (0.5 if has_email else 0.0) + (0.3 if has_phone else 0.0) + (
            0.2 if has_link else 0.0
        )

        bullet_count = sum(
            1
            for line in full.splitlines()
            if line.strip()[:1] in {"-", "*", "•"}
        )
        bullet_score = min(bullet_count / 5, 1.0)
        date_ranges = len(
            re.findall(
                r"(?:19|20)\d{2}\s*(?:-|–|—|to)\s*(?:(?:19|20)\d{2}|present|current)",
                full,
                re.I,
            )
        )
        date_score = 1.0 if date_ranges else 0.3
        structure = (
            0.35 * contact_score
            + 0.25 * sections_ratio
            + 0.20 * bullet_score
            + 0.20 * date_score
        )

        suffix = self.filename.lower().rsplit(".", 1)[-1] if "." in self.filename else ""
        file_format = {"pdf": "PDF", "docx": "DOCX", "txt": "TXT"}.get(suffix, "UNKNOWN")
        score = (
            COMPONENT_WEIGHTS["ats"]["readability"] * readability
            + COMPONENT_WEIGHTS["ats"]["sections"] * sections_ratio
            + COMPONENT_WEIGHTS["ats"]["keyword_coverage"] * keyword_coverage
            + COMPONENT_WEIGHTS["ats"]["structure"] * structure
        ) * 100

        return {
            "readable": word_count >= 20 and bad_ratio < 0.1,
            "format": file_format,
            "word_count": word_count,
            "readability": round(readability, 2),
            "sections_found": sections_found,
            "missing_sections": missing_sections,
            "sections_ratio": round(sections_ratio, 2),
            "keyword_coverage": round(keyword_coverage, 2),
            "keyword_hits": keyword_hits,
            "contact": {
                "email": has_email,
                "phone": has_phone,
                "profile_link": has_link,
            },
            "contact_score": round(contact_score, 2),
            "bullet_count": bullet_count,
            "date_ranges": date_ranges,
            "structure": round(structure, 2),
            "score": round(score, 2),
            "skill_evidence_count": len(skills),
            "experience_detected": bool(experience.get("has_experience")),
            "likely_english": likely_english,
            "language_warning": language_warning,
        }


def _merge_ai_evidence(
    resume: dict,
    role: dict,
    ai_evidence: dict | None,
    resume_text: str = "",
) -> bool:
    if not isinstance(ai_evidence, dict):
        return False

    from backend.utils.ai_analyzer import fuzzy_match_evidence

    used = False
    skill_map = {item["name"].lower(): item for item in resume.get("skills", [])}
    ai_skills = ai_evidence.get("skills") or []
    if isinstance(ai_skills, dict):
        ai_skills = [
            {"name": name, **(value if isinstance(value, dict) else {})}
            for name, value in ai_skills.items()
        ]

    for item in ai_skills if isinstance(ai_skills, list) else []:
        if not isinstance(item, dict):
            continue
        name = _canonical_skill(item.get("name") or item.get("skill") or "")
        if not name:
            continue
        if item.get("evidence_verified") is False:
            continue
        quote_text = str(item.get("evidence_text") or "").strip()
        if not quote_text:
            continue
        if resume_text and not fuzzy_match_evidence(quote_text, resume_text):
            continue

        evidence_label = str(item.get("evidence") or "").lower()
        if evidence_label in {"quantified", "strong"}:
            level = 1.0
        elif evidence_label in {"demonstrated"}:
            level = 0.85
        elif evidence_label in {"partial", "contextual", "listed"}:
            level = 0.6
        elif evidence_label in {"missing", "none"}:
            level = 0.0
        else:
            try:
                level = max(0.0, min(1.0, float(item.get("confidence", 0.6))))
            except (TypeError, ValueError):
                level = 0.6

        if level <= 0:
            continue

        existing = skill_map.get(name.lower())
        if existing:
            if level > existing.get("evidence_level", 0):
                existing["evidence_level"] = level
                existing["evidence"] = evidence_label or existing.get("evidence")
                existing["evidence_text"] = quote_text[:220]
                existing["confidence"] = max(
                    float(existing.get("confidence", 0)), float(level)
                )
                used = True
        elif name.lower() in {
            skill.lower() for skill in role.get("skills_required", []) + role.get("preferred_skills", [])
        }:
            contexts = item.get("contexts") if isinstance(item.get("contexts"), list) else []
            resume["skills"].append(
                {
                    "name": name,
                    "contexts": contexts,
                    "evidence_level": level,
                    "evidence": evidence_label or "ai_detected",
                    "evidence_text": quote_text[:220],
                    "confidence": round(max(level, 0.6), 2),
                }
            )
            skill_map[name.lower()] = resume["skills"][-1]
            used = True

    ai_experience = ai_evidence.get("experience") or {}
    if isinstance(ai_experience, dict) and (
        not resume["experience"].get("has_experience")
        or float(resume["experience"].get("total_months") or 0) <= 0
    ):
        ai_titles = ai_experience.get("roles") or []
        verified_roles = [
            item
            for item in (ai_titles if isinstance(ai_titles, list) else [])
            if isinstance(item, dict)
            and (
                (item.get("title") and (not resume_text or fuzzy_match_evidence(str(item.get("title")), resume_text)))
                or (item.get("company") and (not resume_text or fuzzy_match_evidence(str(item.get("company")), resume_text)))
            )
        ]
        try:
            ai_years = float(ai_experience.get("total_years") or 0)
        except (TypeError, ValueError):
            ai_years = 0
        if verified_roles and 0 < ai_years <= 60 and ai_experience.get("evidence_verified") is not False:
            resume["experience"]["total_years"] = round(ai_years, 1)
            resume["experience"]["total_months"] = int(ai_years * 12)
            resume["experience"]["has_experience"] = True
            resume["experience"]["source"] = "ai"
            resume["experience"]["titles"] = [
                str(item.get("title"))
                for item in verified_roles
                if item.get("title")
            ]
            used = True

    ai_education = ai_evidence.get("education") or {}
    if isinstance(ai_education, dict) and ai_education.get("evidence_verified") is not False:
        education = resume["education"]
        raw_degree = str(ai_education.get("degree") or "").strip()
        if (
            education.get("degree_level") == "unknown"
            and ai_education.get("degree_level")
            and str(ai_education.get("degree_level")).lower() != "unknown"
            and (not resume_text or (raw_degree and fuzzy_match_evidence(raw_degree, resume_text)))
        ):
            level = str(ai_education["degree_level"]).lower()
            if level in DEGREE_RANK:
                education["degree_level"] = level
                education["degree"] = raw_degree or level.title()
                used = True
        for key in ("fields", "certifications", "additional_qualifications"):
            values = [
                str(item).strip()
                for item in _as_list(ai_education.get(key))
                if str(item).strip() and (not resume_text or fuzzy_match_evidence(str(item).strip(), resume_text))
            ]
            for value in values:
                if value not in education[key]:
                    education[key].append(value)
                    used = True

    ai_projects = ai_evidence.get("projects") or []
    if isinstance(ai_projects, list) and not resume.get("projects"):
        for item in ai_projects:
            if not isinstance(item, dict):
                continue
            if item.get("evidence_verified") is False:
                continue
            title = str(item.get("title") or "").strip()[:140]
            description = str(item.get("description") or "").strip()[:700]
            if resume_text and not (
                (title and fuzzy_match_evidence(title, resume_text))
                or (description and fuzzy_match_evidence(description, resume_text))
            ):
                continue
            title = title or "Project"
            technologies = [
                _canonical_skill(value)
                for value in _as_list(item.get("technologies"))
                if _canonical_skill(value)
            ]
            metrics = [str(value) for value in _as_list(item.get("metrics"))]
            body = f"{title} {description} {' '.join(metrics)}".lower()
            resume["projects"].append(
                {
                    "title": title,
                    "description": f"{title}. {description}".strip(),
                    "technologies": technologies,
                    "metrics": metrics,
                    "impact_terms": [term for term in ACTION_TERMS if term in body],
                    "complexity_terms": [
                        term for term in COMPLEXITY_TERMS if term in body
                    ],
                }
            )
            used = True

    return used


class DepthAnalyzer:
    def __init__(self, ai_api_key=None):
        self.ai_api_key = ai_api_key

    async def analyze(
        self,
        text: str,
        raw_role,
        filename: str,
        ai_evidence: dict | None = None,
    ) -> dict:
        role = normalize_role_requirements(raw_role)
        extractor = StructuralExtractor(text, filename, role)
        resume = extractor.extract()
        ai_used = _merge_ai_evidence(resume, role, ai_evidence, resume_text=text)
        result = self.calculate_final_score(resume, role)
        result["ai_assisted"] = ai_used
        result["role"] = role.get("slug") or role.get("title")
        result["scoring_config_version"] = SCORING_CONFIG_VERSION
        return result

    def _score_skills(self, resume: dict, role: dict) -> tuple[float, dict]:
        required = role.get("skills_required") or []
        preferred = role.get("preferred_skills") or []
        matched_map = {
            item["name"].lower(): item
            for item in resume.get("skills", [])
            if item.get("evidence_level", 0) > 0
        }
        required_matched = [
            skill for skill in required if skill.lower() in matched_map
        ]
        required_missing = [
            skill for skill in required if skill.lower() not in matched_map
        ]
        preferred_matched = [
            skill for skill in preferred if skill.lower() in matched_map
        ]
        preferred_missing = [
            skill for skill in preferred if skill.lower() not in matched_map
        ]

        coverage = len(required_matched) / len(required) if required else 0.0
        contextual = [
            skill
            for skill in required_matched
            if any(
                context in {"experience", "projects"}
                for context in matched_map[skill.lower()].get("contexts", [])
            )
        ]
        context_ratio = len(contextual) / len(required) if required else 0.0
        evidence_levels = [
            float(matched_map[skill.lower()].get("evidence_level", 0))
            for skill in required_matched
        ]
        evidence_ratio = (
            sum(evidence_levels) / len(required) if required else 0.0
        )
        preferred_bonus = (
            (len(preferred_matched) / len(preferred)) * PREFERRED_SKILL_BONUS_MAX
            if preferred
            else 0.0
        )

        weights = COMPONENT_WEIGHTS["skills"]
        score = (
            weights["required_coverage"] * coverage
            + weights["contextual_relevance"] * context_ratio
            + weights["evidence_proficiency"] * evidence_ratio
        ) * 100
        score = min(100.0, score + preferred_bonus)

        details = {
            "required_coverage": round(coverage * 100, 2),
            "contextual_relevance": round(context_ratio * 100, 2),
            "evidence_proficiency": round(evidence_ratio * 100, 2),
            "preferred_bonus": round(preferred_bonus, 2),
            "required_matched": required_matched,
            "required_missing": required_missing,
            "preferred_matched": preferred_matched,
            "preferred_missing": preferred_missing,
            "matched_evidence": [
                {
                    "name": skill,
                    "evidence": matched_map[skill.lower()].get("evidence"),
                    "contexts": matched_map[skill.lower()].get("contexts", []),
                    "confidence": matched_map[skill.lower()].get("confidence"),
                }
                for skill in required_matched
            ],
        }
        return round(score, 2), details

    def _score_experience(self, resume: dict, role: dict) -> tuple[float, dict]:
        experience = resume["experience"]
        required_years = float(role.get("min_experience") or 0)
        total_years = float(experience.get("total_years") or 0)
        total_months = int(experience.get("total_months") or 0)
        has_experience = bool(experience.get("has_experience"))

        if required_years <= 0:
            years_ratio = 1.0
            stability = 1.0 if not has_experience else min(total_months / 24, 1.0)
        else:
            years_ratio = min(total_years / required_years, 1.0)
            stability = min(total_months / 24, 1.0) if total_months else 0.0

        required = role.get("skills_required") or []
        skills_used = experience.get("skills_used") or []
        skills_used_ratio = min(1.0, len(skills_used) / len(required)) if required else 0.0
        relevance = float(experience.get("role_relevance") or 0)
        if required_years <= 0 and not has_experience:
            relevance = max(relevance, 0.6)

        weights = COMPONENT_WEIGHTS["experience"]
        score = (
            weights["years"] * years_ratio
            + weights["role_relevance"] * relevance
            + weights["skills_used"] * skills_used_ratio
            + weights["stability"] * stability
        ) * 100

        details = {
            "required_years": required_years,
            "total_years": total_years,
            "years_match": round(years_ratio * 100, 2),
            "role_relevance": round(relevance * 100, 2),
            "skills_used": skills_used,
            "skills_used_match": round(skills_used_ratio * 100, 2),
            "stability": round(stability * 100, 2),
            "titles": experience.get("titles", []),
            "has_experience": has_experience,
        }
        return round(score, 2), details

    def _score_education(self, resume: dict, role: dict) -> tuple[float, dict]:
        education = resume["education"]
        requirements = role.get("education_required") or {}
        required_levels = requirements.get("levels") or ["bachelor"]
        required_level = max(
            (DEGREE_RANK.get(str(level).lower(), 0) for level in required_levels),
            default=DEGREE_RANK["bachelor"],
        )
        candidate_level = DEGREE_RANK.get(education.get("degree_level", "unknown"), 0)

        if required_level <= 0:
            degree_ratio = 1.0
        elif candidate_level >= required_level:
            degree_ratio = 1.0
        elif candidate_level == required_level - 1:
            degree_ratio = 0.55
        elif candidate_level == 0:
            degree_ratio = 0.35
        else:
            degree_ratio = 0.25

        required_fields = [
            _canonical_field(field) for field in requirements.get("fields") or []
        ]
        candidate_fields = [
            _canonical_field(field) for field in education.get("fields") or []
        ]
        if not required_fields:
            field_ratio = 1.0
        elif any(
            required in candidate or candidate in required
            for required in required_fields
            for candidate in candidate_fields
        ):
            field_ratio = 1.0
        elif candidate_fields:
            field_ratio = 0.35
        elif education.get("relevant_certifications"):
            field_ratio = 0.7
        else:
            field_ratio = 0.4

        relevant_certs = education.get("relevant_certifications") or []
        cert_ratio = min(len(relevant_certs) / 2, 1.0)
        additional_ratio = min(
            len(education.get("additional_qualifications") or []) / 2, 1.0
        )

        weights = COMPONENT_WEIGHTS["education"]
        score = (
            weights["degree"] * degree_ratio
            + weights["field"] * field_ratio
            + weights["certifications"] * cert_ratio
            + weights["additional_qualifications"] * additional_ratio
        ) * 100

        details = {
            "degree": education.get("degree"),
            "degree_level": education.get("degree_level"),
            "required_level": required_levels,
            "degree_match": round(degree_ratio * 100, 2),
            "fields": education.get("fields", []),
            "required_fields": required_fields,
            "field_match": round(field_ratio * 100, 2),
            "relevant_certifications": relevant_certs,
            "certification_match": round(cert_ratio * 100, 2),
            "additional_qualifications": education.get("additional_qualifications", []),
            "additional_match": round(additional_ratio * 100, 2),
        }
        return round(score, 2), details

    def _score_project_block(self, project: dict, role: dict) -> float:
        required = role.get("skills_required") or []
        preferred = role.get("preferred_skills") or []
        text = project.get("description", "")
        technologies = _dedupe_skills(project.get("technologies") or [])
        domain_hits = [
            skill
            for skill in required + preferred
            if _skill_in_text(skill, text) or _skill_in_text(skill, " ".join(technologies))
        ]
        domain_ratio = (
            min(len(domain_hits) / min(len(required), 6), 1.0) if required else 1.0
        )
        technical_depth = min(len(technologies) / 5, 1.0)
        complexity = min(len(project.get("complexity_terms") or []) / 4, 1.0)
        impact = min(
            (
                len(project.get("metrics") or []) * 2
                + len(project.get("impact_terms") or [])
            )
            / 6,
            1.0,
        )
        weights = COMPONENT_WEIGHTS["projects"]
        score = (
            weights["domain"] * domain_ratio
            + weights["technical_depth"] * technical_depth
            + weights["complexity"] * complexity
            + weights["impact"] * impact
        ) * 100
        project["_score_details"] = {
            "domain_match": round(domain_ratio * 100, 2),
            "technical_depth": round(technical_depth * 100, 2),
            "complexity": round(complexity * 100, 2),
            "impact": round(impact * 100, 2),
            "domain_hits": domain_hits,
        }
        return round(score, 2)

    def _score_projects(self, resume: dict, role: dict) -> tuple[float, dict]:
        projects = resume.get("projects") or []
        if not projects:
            return 0.0, {"projects": [], "best_project": None}

        scores = []
        project_details = []
        for project in projects:
            score = self._score_project_block(project, role)
            scores.append(score)
            project_details.append(
                {
                    "title": project.get("title"),
                    "score": score,
                    "technologies": project.get("technologies", []),
                    "metrics": project.get("metrics", []),
                    "evidence": project.get("_score_details", {}),
                }
            )
        top_scores = sorted(scores, reverse=True)[:2]
        score = sum(top_scores) / len(top_scores)
        best = project_details[scores.index(max(scores))]
        return round(score, 2), {
            "projects": project_details,
            "best_project": best,
            "project_count": len(projects),
        }

    def _score_ats(self, resume: dict, role: dict) -> tuple[float, dict]:
        ats = resume["ats_quality"]
        return float(ats.get("score") or 0), ats

    def calculate_final_score(self, resume: dict, role: dict) -> dict:
        skills_score, skills_details = self._score_skills(resume, role)
        experience_score, experience_details = self._score_experience(resume, role)
        education_score, education_details = self._score_education(resume, role)
        projects_score, projects_details = self._score_projects(resume, role)
        ats_score, ats_details = self._score_ats(resume, role)

        scores = {
            "skills": skills_score,
            "experience": experience_score,
            "education": education_score,
            "projects": projects_score,
            "ats": ats_score,
        }
        final_score = round(
            sum(scores[key] * OVERALL_WEIGHTS[key] for key in OVERALL_WEIGHTS), 2
        )
        band = classify_ats_band(final_score)
        feedback = self._generate_feedback(scores, resume, role, {
            "skills": skills_details,
            "experience": experience_details,
            "education": education_details,
            "projects": projects_details,
            "ats": ats_details,
        })
        report = self._build_report(
            scores, feedback, resume, role, final_score, band, skills_details
        )
        missing = skills_details["required_missing"]

        return {
            "parameter_scores": scores,
            "final_score": final_score,
            "decision": band,
            "band": band,
            "breakdown": {
                "skills": scores["skills"],
                "experience": scores["experience"],
                "education": scores["education"],
                "projects": scores["projects"],
                "format": scores["ats"],
            },
            "feedback": feedback,
            "recommendation": band,
            "recommendation_reasoning": self._reasoning(
                scores, role, final_score, band, skills_details
            ),
            "final_report": report,
            "matched_skills": skills_details["required_matched"],
            "missing_skills": missing,
            "preferred_matched": skills_details["preferred_matched"],
            "preferred_missing": skills_details["preferred_missing"],
            "component_details": {
                "skills": skills_details,
                "experience": experience_details,
                "education": education_details,
                "projects": projects_details,
                "ats": ats_details,
            },
            "evidence": {
                "skills": {
                    "required": role.get("skills_required", []),
                    "matched": skills_details["required_matched"],
                    "missing": missing,
                    "preferred_matched": skills_details["preferred_matched"],
                    "coverage": skills_details["required_coverage"],
                    "contextual_relevance": skills_details["contextual_relevance"],
                    "evidence_proficiency": skills_details["evidence_proficiency"],
                },
                "experience": {
                    "total_years": experience_details["total_years"],
                    "required_years": experience_details["required_years"],
                    "role_relevance": experience_details["role_relevance"],
                    "skills_used": experience_details["skills_used"],
                },
                "education": {
                    "degree": education_details["degree"],
                    "fields": education_details["fields"],
                    "relevant_certifications": education_details["relevant_certifications"],
                },
                "projects": {
                    "count": projects_details.get("project_count", 0),
                    "best": projects_details.get("best_project"),
                },
                "ats": {
                    "format": ats_details.get("format"),
                    "word_count": ats_details.get("word_count"),
                    "sections_found": ats_details.get("sections_found"),
                    "missing_sections": ats_details.get("missing_sections"),
                    "keyword_coverage": ats_details.get("keyword_coverage"),
                    "contact": ats_details.get("contact"),
                    "likely_english": ats_details.get("likely_english", True),
                    "language_warning": ats_details.get("language_warning", ""),
                },
                "scoring_config_version": SCORING_CONFIG_VERSION,
                "weights": OVERALL_WEIGHTS,
            },
        }

    def _generate_feedback(self, scores: dict, resume: dict, role: dict, details: dict) -> dict:
        skills = details["skills"]
        experience = details["experience"]
        education = details["education"]
        projects = details["projects"]
        ats = details["ats"]

        coverage = skills["required_coverage"]
        if coverage >= 80:
            skills_message = (
                f"Strong required-skill coverage ({coverage}%). "
                f"{len(skills['required_matched'])} of {len(role.get('skills_required', []))} required skills found."
            )
        elif coverage >= 50:
            skills_message = (
                f"Partial required-skill coverage ({coverage}%). "
                f"Missing: {', '.join(skills['required_missing'][:4]) or 'none'}."
            )
        else:
            skills_message = (
                f"Low required-skill coverage ({coverage}%). "
                f"Missing: {', '.join(skills['required_missing'][:5]) or 'none'}."
            )
        if skills["preferred_matched"]:
            skills_message += f" Preferred matches: {', '.join(skills['preferred_matched'][:3])}."

        if experience["required_years"] <= 0:
            experience_message = (
                f"Entry-level role; professional experience is not required. "
                f"Detected {experience['total_years']} years."
            )
        else:
            experience_message = (
                f"Detected {experience['total_years']} years against a "
                f"{experience['required_years']:g}-year requirement. "
                f"Relevant role evidence: {experience['role_relevance']}%."
            )

        education_message = (
            f"Degree: {education['degree'] or 'Unknown'} "
            f"({education['degree_level']}). "
            f"Field match: {education['field_match']}%. "
            f"Relevant certifications: {len(education['relevant_certifications'])}."
        )

        if projects.get("project_count"):
            best = projects.get("best_project") or {}
            projects_message = (
                f"{projects['project_count']} project(s) detected. "
                f"Strongest project score: {best.get('score', 0)}% with "
                f"{len(best.get('technologies', []))} technologies and "
                f"{len(best.get('metrics', []))} metric(s)."
            )
        else:
            projects_message = "No project section with technical evidence was detected."

        ats_message = (
            f"{ats.get('format', 'UNKNOWN')} file, {ats.get('word_count', 0)} words. "
            f"Keyword coverage: {round((ats.get('keyword_coverage') or 0) * 100)}%. "
            f"Missing sections: {', '.join(ats.get('missing_sections') or []) or 'none'}."
        )

        return {
            "skills": skills_message,
            "experience": experience_message,
            "education": education_message,
            "projects": projects_message,
            "ats": ats_message,
        }

    def _reasoning(
        self,
        scores: dict,
        role: dict,
        final_score: float,
        band: str | None,
        skills_details: dict,
    ) -> str:
        top_gap = skills_details["required_missing"][:3]
        return (
            f"The deterministic ATS scored {final_score:.2f}/100 for {role.get('title')}, "
            f"placing the application in '{band or 'Unscored'}'. "
            f"Skills contributed {scores['skills']:.1f}, experience {scores['experience']:.1f}, "
            f"education {scores['education']:.1f}, projects {scores['projects']:.1f}, and "
            f"ATS/format {scores['ats']:.1f}. "
            f"Top missing required skills: {', '.join(top_gap) or 'none'}."
        )

    def _build_report(
        self,
        scores: dict,
        feedback: dict,
        resume: dict,
        role: dict,
        final_score: float,
        band: str | None,
        skills_details: dict,
    ) -> dict:
        missing = list(skills_details.get("required_missing") or [])
        matched = list(skills_details.get("required_matched") or [])

        def status(value: float) -> str:
            if value >= 75:
                return "Strength"
            if value >= 50:
                return "Developing"
            return "Gap"

        ats = resume.get("ats_quality") or {}
        projects = resume.get("projects") or []
        experience = resume.get("experience") or {}
        education = resume.get("education") or {}

        exp_years = experience.get("total_years", 0)
        req_years = role.get("min_experience", 0)
        deg = education.get("degree")

        category_analysis = {
            "skills": {
                "status": status(scores["skills"]),
                "strengths": [f"Matched {len(matched)} key required skills ({', '.join(matched[:4])})"] if matched else [],
                "weaknesses": [f"Missing core required skills: {', '.join(missing[:5])}"] if missing else [],
                "recommendations": [
                    "Add missing required skills only where you have real evidence.",
                    "Show each key skill inside a project or work bullet, not only in a list.",
                ],
            },
            "experience": {
                "status": status(scores["experience"]),
                "strengths": (
                    [f"{exp_years:g} years of industry experience across {len(experience.get('titles', []))} role title(s)"]
                    if exp_years > 0
                    else (["Meets entry-level criteria where formal experience is not strictly required"] if req_years <= 0 else [])
                ),
                "weaknesses": (
                    [f"Lacks required experience: {exp_years:g} years detected against a {req_years:g}-year requirement for this role"]
                    if req_years > 0 and exp_years < req_years
                    else []
                ),
                "recommendations": [
                    "Use the STAR format for each role.",
                    "Quantify outcomes with numbers, percentages, or time saved.",
                ],
            },
            "education": {
                "status": status(scores["education"]),
                "strengths": (
                    [f"Holds degree: {deg} in {', '.join(education.get('fields', []) or ['relevant field'])}"]
                    if deg and deg != "Unknown"
                    else []
                ),
                "weaknesses": (
                    ["No formal degree or technical field qualification detected in resume."]
                    if not deg or deg == "Unknown"
                    else []
                ),
                "recommendations": [
                    "List relevant coursework and certifications.",
                    "Include the field of study clearly.",
                ],
            },
            "projects": {
                "status": status(scores["projects"]),
                "strengths": (
                    [f"Sound project portfolio: {len(projects)} technical project(s) demonstrated with practical application"]
                    if projects
                    else []
                ),
                "weaknesses": (
                    ["No technical project portfolio found demonstrating practical implementation of key skills."]
                    if not projects
                    else (["Projects lack sufficient technical depth, architectural detail, or quantifiable engineering impact."] if scores["projects"] < 50 else [])
                ),
                "recommendations": [
                    "Describe architecture, tools, and measurable impact for each project.",
                    "Link the repository or live demo where possible.",
                ],
            },
            "presentation": {
                "status": status(scores["ats"]),
                "strengths": [
                    f"Sections found: {', '.join(ats.get('sections_found') or []) or 'none'}"
                ],
                "weaknesses": [
                    f"Missing sections: {', '.join(ats.get('missing_sections') or []) or 'none'}"
                ] if ats.get('missing_sections') else [],
                "recommendations": [
                    "Use standard section headings and a clean single-column layout.",
                    "Include email, phone, and a portfolio or GitHub link.",
                ],
            },
        }

        action_plan = []
        if missing:
            action_plan.append(
                f"Add evidence for missing required skills: {', '.join(missing[:4])}."
            )
        if scores["projects"] < 50:
            action_plan.append(
                "Add one detailed technical project with architecture, tools, and measurable outcomes."
            )
        if scores["ats"] < 70:
            action_plan.append(
                "Fix resume structure: standard headings, contact details, and scannable bullets."
            )
        if scores["experience"] < 60:
            action_plan.append(
                "Rewrite experience bullets with action verbs and quantified results."
            )
        if not action_plan:
            action_plan.append(
                "Keep the current structure and tailor the summary to this role."
            )

        return {
            "executive_summary": (
                f"The deterministic ATS scored {final_score:.2f}/100 for {role.get('title')} "
                f"and placed the application in '{band or 'Unscored'}'. "
                f"{feedback['skills']} {feedback['experience']} {feedback['projects']}"
            ),
            "ats_band": band,
            "scoring_config_version": SCORING_CONFIG_VERSION,
            "category_analysis": category_analysis,
            "skills_gap_analysis": {
                "high_priority_missing": missing[:3],
                "medium_priority_missing": missing[3:6],
                "learning_roadmap": [
                    f"Build a small project that uses {skill}."
                    for skill in missing[:3]
                ],
            },
            "experience_enhancement": [
                "Lead each bullet with an action verb.",
                "Add scale and outcome numbers to at least half of your bullets.",
            ],
            "project_showcase_tips": [
                "Explain the problem, architecture, trade-offs, and result.",
                "Include a repository link and a short demo description.",
            ],
            "ats_optimization_checklist": [
                "Use standard headings: Summary, Skills, Experience, Education, Projects.",
                "Keep the layout single-column and avoid tables or text boxes.",
                "Include email, phone, and a professional profile link.",
                "Put the most relevant skills in the top half of page one.",
            ],
            "action_plan": action_plan,
            "weights": OVERALL_WEIGHTS,
        }
