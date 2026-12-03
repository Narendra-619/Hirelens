# Job roles and ATS policy constants.
#
# Scoring weights and band labels live in backend/scoring_config.py. This file
# keeps the role definitions and the threshold constants used by the seed,
# scoring config, and API payloads.

ATS_STRONG_MATCH_MIN = 80
ATS_SHORTLIST_MIN = 70
ATS_HOLD_MIN = 50

ROLE_LABELS = {
    "Cybersecurity": "Cybersecurity Engineer",
    "FullStackDeveloper": "Full Stack Developer",
    "DataScienceEngineer": "Data Science Engineer",
    "AIMLEngineer": "AI/ML Engineer",
    "CloudDevOpsEngineer": "Cloud DevOps Engineer",
}

JOB_ROLES = {
    "Cybersecurity": {
        "title": "Cybersecurity Engineer",
        "employment_type": "entry",
        "job_domain": "security",
        "description": (
            "Entry-level Cybersecurity Engineer responsible for protecting applications, "
            "networks, and cloud environments. The role monitors threats, investigates "
            "incidents, performs vulnerability assessments, and helps teams ship secure systems."
            "\nEmployment type: entry"
            "\nMinimum experience: 1 year"
            "\nPreferred skills: SIEM, Splunk, Wireshark, Burp Suite, Metasploit, ISO 27001, "
            "Cloud Security, Python, PowerShell, Incident Response"
            "\nResponsibilities: Monitor security alerts; Investigate incidents; Perform "
            "vulnerability assessments; Harden Linux and network systems; Document risk and "
            "compliance findings; Support secure application reviews"
        ),
        "skills_required": [
            "Network Security",
            "Cryptography",
            "Ethical Hacking",
            "Penetration Testing",
            "Linux",
            "Firewalls",
            "Intrusion Detection Systems",
            "Vulnerability Assessment",
            "SIEM",
            "Incident Response",
            "Risk Management",
            "Compliance",
        ],
        "preferred_skills": [
            "Splunk",
            "Wireshark",
            "Burp Suite",
            "Metasploit",
            "ISO 27001",
            "Cloud Security",
            "Python",
            "PowerShell",
        ],
        "responsibilities": [
            "Monitor security alerts and investigate incidents",
            "Perform vulnerability assessments and penetration tests",
            "Harden Linux, network, and cloud environments",
            "Document risk, compliance, and remediation findings",
        ],
        "min_experience": 1,
        "education_required": {
            "levels": ["bachelor"],
            "degree": "B.Tech/B.E./BSc in Computer Science, IT, or Cybersecurity",
            "fields": [
                "computer science",
                "information technology",
                "cybersecurity",
                "information security",
            ],
            "equivalents": ["B.Tech", "B.E.", "BSc Computer Science", "BCA", "MCA"],
        },
    },
    "FullStackDeveloper": {
        "title": "Full Stack Developer",
        "employment_type": "entry",
        "job_domain": "web",
        "description": (
            "Entry-level Full Stack Developer who builds responsive web applications and "
            "the APIs behind them. The role works across frontend, backend, database, and "
            "deployment tasks in a small product team."
            "\nEmployment type: entry"
            "\nMinimum experience: 0 years"
            "\nPreferred skills: TypeScript, Next.js, Docker, CI/CD, PostgreSQL, Testing, "
            "AWS, Vercel, Redis"
            "\nResponsibilities: Build responsive user interfaces; Develop REST APIs; Design "
            "database schemas; Implement authentication and authorization; Deploy and monitor "
            "applications; Debug production issues"
        ),
        "skills_required": [
            "HTML",
            "CSS",
            "JavaScript",
            "React",
            "Node.js",
            "Express.js",
            "MongoDB",
            "SQL",
            "REST APIs",
            "Git",
            "Authentication",
            "Deployment",
        ],
        "preferred_skills": [
            "TypeScript",
            "Next.js",
            "Docker",
            "CI/CD",
            "PostgreSQL",
            "Testing",
            "AWS",
            "Vercel",
            "Redis",
        ],
        "responsibilities": [
            "Build responsive user interfaces",
            "Develop and consume REST APIs",
            "Design relational and document database schemas",
            "Implement authentication and authorization",
            "Deploy and monitor web applications",
        ],
        "min_experience": 0,
        "education_required": {
            "levels": ["bachelor"],
            "degree": "B.Tech/B.E./BSc in Computer Science, IT, or Software Engineering",
            "fields": [
                "computer science",
                "information technology",
                "software engineering",
            ],
            "equivalents": ["B.Tech", "B.E.", "BSc Computer Science", "BCA", "MCA"],
        },
    },
    "DataScienceEngineer": {
        "title": "Data Science Engineer",
        "employment_type": "entry",
        "job_domain": "data",
        "description": (
            "Entry-level Data Science Engineer who turns raw data into models and decisions. "
            "The role covers data cleaning, exploratory analysis, feature engineering, model "
            "evaluation, and communicating results to product teams."
            "\nEmployment type: entry"
            "\nMinimum experience: 1 year"
            "\nPreferred skills: scikit-learn, SQL, Power BI, Tableau, Statistics, A/B Testing, "
            "Airflow, Cloud, Git"
            "\nResponsibilities: Clean and explore datasets; Build and evaluate models; Create "
            "dashboards; Communicate findings; Maintain reproducible notebooks and pipelines"
        ),
        "skills_required": [
            "Python",
            "Statistics",
            "Probability",
            "Pandas",
            "NumPy",
            "Data Visualization",
            "Machine Learning",
            "SQL",
            "Data Cleaning",
            "Feature Engineering",
            "Model Evaluation",
            "Jupyter Notebook",
        ],
        "preferred_skills": [
            "scikit-learn",
            "Power BI",
            "Tableau",
            "A/B Testing",
            "Airflow",
            "Cloud",
            "Git",
        ],
        "responsibilities": [
            "Clean and explore structured datasets",
            "Build and evaluate machine learning models",
            "Create dashboards and communicate findings",
            "Maintain reproducible notebooks and data pipelines",
        ],
        "min_experience": 1,
        "education_required": {
            "levels": ["bachelor"],
            "degree": "B.Tech/B.E./BSc in Computer Science, IT, Data Science, Statistics, or Mathematics",
            "fields": [
                "computer science",
                "information technology",
                "data science",
                "statistics",
                "mathematics",
            ],
            "equivalents": ["B.Tech", "B.E.", "BSc Computer Science", "BCA", "MCA"],
        },
    },
    "AIMLEngineer": {
        "title": "AI/ML Engineer",
        "employment_type": "entry",
        "job_domain": "ai",
        "description": (
            "Entry-level AI/ML Engineer who builds, evaluates, and deploys machine learning "
            "systems. The role spans data preparation, model training, experimentation, and "
            "production deployment for NLP or computer vision use cases."
            "\nEmployment type: entry"
            "\nMinimum experience: 1 year"
            "\nPreferred skills: PyTorch, TensorFlow, scikit-learn, LLMs, MLOps, Docker, AWS, "
            "NLP, Computer Vision, Git"
            "\nResponsibilities: Prepare training data; Train and evaluate models; Build "
            "inference services; Deploy models; Monitor model quality; Document experiments"
        ),
        "skills_required": [
            "Python",
            "Machine Learning",
            "Deep Learning",
            "Neural Networks",
            "TensorFlow",
            "PyTorch",
            "Natural Language Processing",
            "Computer Vision",
            "Data Preprocessing",
            "Model Deployment",
            "Linear Algebra",
            "Calculus",
        ],
        "preferred_skills": [
            "scikit-learn",
            "LLMs",
            "MLOps",
            "Docker",
            "AWS",
            "Git",
            "Optimization Techniques",
        ],
        "responsibilities": [
            "Prepare and validate training data",
            "Train, evaluate, and tune machine learning models",
            "Build inference services and deploy models",
            "Monitor model quality and document experiments",
        ],
        "min_experience": 1,
        "education_required": {
            "levels": ["bachelor"],
            "degree": "B.Tech/B.E./M.Tech/M.Sc in Computer Science, AI/ML, Data Science, or Mathematics",
            "fields": [
                "computer science",
                "artificial intelligence",
                "machine learning",
                "data science",
                "mathematics",
            ],
            "equivalents": ["B.Tech", "B.E.", "M.Tech", "M.Sc", "BCA", "MCA"],
        },
    },
    "CloudDevOpsEngineer": {
        "title": "Cloud DevOps Engineer",
        "employment_type": "entry",
        "job_domain": "cloud",
        "description": (
            "Entry-level Cloud DevOps Engineer who automates cloud infrastructure, delivery "
            "pipelines, and reliable application deployments. The role covers Linux, networking, "
            "containers, infrastructure as code, automation, and observability."
            "\nEmployment type: entry"
            "\nMinimum experience: 1 year"
            "\nPreferred skills: Azure, GCP, Jenkins, GitHub Actions, Ansible, Prometheus, "
            "Grafana, Helm"
            "\nResponsibilities: Provision cloud infrastructure with Terraform; Build CI/CD "
            "pipelines; Containerize and orchestrate workloads with Docker and Kubernetes; "
            "Automate operations with Bash and Python; Monitor systems and harden cloud security"
        ),
        "skills_required": [
            "Linux",
            "Networking",
            "AWS",
            "Docker",
            "Kubernetes",
            "CI/CD",
            "Terraform",
            "Git",
            "Bash",
            "Python",
            "Infrastructure as Code",
            "Cloud Monitoring",
        ],
        "preferred_skills": [
            "Azure",
            "GCP",
            "Jenkins",
            "GitHub Actions",
            "Ansible",
            "Prometheus",
            "Grafana",
            "Helm",
        ],
        "responsibilities": [
            "Provision cloud infrastructure with Terraform",
            "Build and maintain CI/CD pipelines",
            "Containerize and orchestrate workloads with Docker and Kubernetes",
            "Automate operations with Bash and Python",
            "Monitor systems and harden cloud security",
        ],
        "min_experience": 1,
        "education_required": {
            "levels": ["bachelor"],
            "degree": "B.Tech/B.E./BSc in Computer Science, IT, or Software Engineering",
            "fields": [
                "computer science",
                "information technology",
                "software engineering",
            ],
            "equivalents": ["B.Tech", "B.E.", "BSc Computer Science", "BCA", "MCA"],
        },
    },
}
