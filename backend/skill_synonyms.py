"""Skill synonyms and canonicalization configurations for HireLens.

Provides a unified synonym map and normalization helper for Round 1 resume
evidence extraction, ensuring skill representations align with role specifications.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Set

# Comprehensive synonym mapping from lowercase aliases to canonical skill names
SKILL_SYNONYMS: Dict[str, str] = {
    # DevOps / Cloud / Containers
    "k8s": "Kubernetes",
    "kubernetes": "Kubernetes",
    "docker": "Docker",
    "containerization": "Docker",
    "iac": "Infrastructure as Code",
    "infrastructure as code": "Infrastructure as Code",
    "terraform": "Terraform",
    "ansible": "Ansible",
    "ci/cd": "CI/CD",
    "ci cd": "CI/CD",
    "ci-cd": "CI/CD",
    "continuous integration": "CI/CD",
    "continuous delivery": "CI/CD",
    "continuous deployment": "CI/CD",
    "jenkins": "Jenkins",
    "cloud monitoring": "Cloud Monitoring",
    "monitoring": "Cloud Monitoring",
    "prometheus": "Prometheus",
    "grafana": "Grafana",
    "helm": "Helm",
    "bash": "Bash",
    "shell": "Bash",
    "shell scripting": "Bash",
    "bash scripting": "Bash",
    "linux": "Linux",
    "unix": "Linux",
    "ubuntu": "Linux",
    "rhel": "Linux",
    "centos": "Linux",
    "aws": "AWS",
    "amazon web services": "AWS",
    "gcp": "GCP",
    "google cloud": "GCP",
    "google cloud platform": "GCP",
    "azure": "Azure",
    "microsoft azure": "Azure",

    # Web & Full Stack
    "node": "Node.js",
    "nodejs": "Node.js",
    "node.js": "Node.js",
    "react": "React",
    "reactjs": "React",
    "react.js": "React",
    "express": "Express.js",
    "expressjs": "Express.js",
    "express.js": "Express.js",
    "next": "Next.js",
    "nextjs": "Next.js",
    "next.js": "Next.js",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "html": "HTML",
    "html5": "HTML",
    "css": "CSS",
    "css3": "CSS",
    "git": "Git",
    "github": "Git",
    "gitlab": "Git",
    "rest": "REST APIs",
    "rest api": "REST APIs",
    "rest apis": "REST APIs",
    "restful api": "REST APIs",
    "restful apis": "REST APIs",
    "restful web services": "REST APIs",
    "restful services": "REST APIs",
    "authentication": "Authentication",
    "auth": "Authentication",
    "jwt": "Authentication",
    "oauth": "Authentication",
    "authorization": "Authorization",
    "rbac": "Authorization",
    "deployment": "Deployment",
    "deploy": "Deployment",

    # Databases
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "mongo": "MongoDB",
    "mongodb": "MongoDB",
    "sql": "SQL",
    "mysql": "SQL",
    "sqlite": "SQL",
    "redis": "Redis",

    # AI / ML / Data Science
    "py": "Python",
    "python": "Python",
    "python3": "Python",
    "ml": "Machine Learning",
    "machine learning": "Machine Learning",
    "dl": "Deep Learning",
    "deep learning": "Deep Learning",
    "nlp": "Natural Language Processing",
    "natural language processing": "Natural Language Processing",
    "cv": "Computer Vision",
    "computer vision": "Computer Vision",
    "tf": "TensorFlow",
    "tensorflow": "TensorFlow",
    "torch": "PyTorch",
    "pytorch": "PyTorch",
    "scikit-learn": "scikit-learn",
    "scikit learn": "scikit-learn",
    "sklearn": "scikit-learn",
    "pandas": "Pandas",
    "numpy": "NumPy",
    "data visualization": "Data Visualization",
    "visualization": "Data Visualization",
    "tableau": "Tableau",
    "powerbi": "Power BI",
    "power bi": "Power BI",
    "data cleaning": "Data Cleaning",
    "data preprocessing": "Data Preprocessing",
    "feature engineering": "Feature Engineering",
    "model evaluation": "Model Evaluation",
    "model deployment": "Model Deployment",
    "jupyter": "Jupyter Notebook",
    "jupyter notebook": "Jupyter Notebook",
    "statistics": "Statistics",
    "probability": "Probability",

    # Cybersecurity
    "siem": "SIEM",
    "siem tools": "SIEM",
    "ids": "Intrusion Detection Systems",
    "intrusion detection systems": "Intrusion Detection Systems",
    "vulnerability assessment": "Vulnerability Assessment",
    "vulnerability scan": "Vulnerability Assessment",
    "vulnerability scanning": "Vulnerability Assessment",
    "penetration testing": "Penetration Testing",
    "pen test": "Penetration Testing",
    "pentest": "Penetration Testing",
    "ethical hacking": "Ethical Hacking",
    "network security": "Network Security",
    "firewalls": "Firewalls",
    "firewall": "Firewalls",
    "incident response": "Incident Response",
    "risk management": "Risk Management",
    "compliance": "Compliance",
    "cryptography": "Cryptography",
}


def normalize_skill_name(
    name: str,
    required_skills: Optional[List[str]] = None,
) -> str:
    """
    Normalizes a skill name against the synonym map and given required skills.

    If the skill or its synonym matches one of the required_skills, the exact string
    from required_skills is returned. Otherwise, the canonical synonym or cleaned name
    is returned.
    """
    if not name or not isinstance(name, str):
        return ""

    cleaned = name.strip()
    if not cleaned:
        return ""

    lower_cleaned = cleaned.lower()

    # 1. Check if required_skills are provided
    if required_skills:
        # Direct case-insensitive match against required_skills
        for req in required_skills:
            if req and req.strip().lower() == lower_cleaned:
                return req.strip()

        # Check canonical synonym against required_skills
        canonical = SKILL_SYNONYMS.get(lower_cleaned)
        if canonical:
            canonical_lower = canonical.lower()
            for req in required_skills:
                if req and (
                    req.strip().lower() == canonical_lower
                    or SKILL_SYNONYMS.get(req.strip().lower(), "").lower() == canonical_lower
                ):
                    return req.strip()

    # 2. Check canonical synonym map
    if lower_cleaned in SKILL_SYNONYMS:
        return SKILL_SYNONYMS[lower_cleaned]

    # 3. Clean fallback
    return cleaned


def format_synonym_guide_for_prompt(limit: int = 25) -> str:
    """Formats a concise synonym guide to include in the LLM prompt."""
    examples = [
        "K8s -> Kubernetes",
        "Node / NodeJS -> Node.js",
        "ReactJS -> React",
        "TS -> TypeScript",
        "JS -> JavaScript",
        "Postgres -> PostgreSQL",
        "Mongo -> MongoDB",
        "IaC -> Infrastructure as Code",
        "CI/CD -> CI/CD",
        "sklearn -> scikit-learn",
        "TF -> TensorFlow",
        "PyTorch -> PyTorch",
        "NLP -> Natural Language Processing",
        "CV -> Computer Vision",
        "PowerBI -> Power BI",
        "Pentest -> Penetration Testing",
        "SIEM Tools -> SIEM",
        "Bash / Shell -> Bash",
    ]
    return ", ".join(examples[:limit])

