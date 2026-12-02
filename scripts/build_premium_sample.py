"""Build the public sample of the $9 premium report from a FICTIONAL résumé and job description.

    python3 scripts/build_premium_sample.py docs/revenue/sample/premium_report_sample.pdf
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.services.document_service import PreparedDocuments  # noqa: E402
from api.services.premium_report_service import generate_premium_report_for_documents  # noqa: E402
from resume_screener.models import AnalysisMode, ExtractedDocument  # noqa: E402

RESUME = """Sam Placeholder (fictional sample)
sam.placeholder@example.com | linkedin.com/in/sample-only

EDUCATION
B.E. Biomedical Engineering, Example State University, 2026

EXPERIENCE
Undergraduate Research Assistant, Tissue Engineering Lab
- Maintained mammalian cell culture under aseptic technique for a bioreactor study
- Analyzed growth data in Python and MATLAB and presented results at lab meetings
- Wrote standard operating procedures for media preparation

PROJECTS
Senior design: low-cost perfusion bioreactor prototype; built and tested 2 versions

SKILLS
Python, MATLAB, cell culture, aseptic technique, SolidWorks, statistical analysis
"""
JOB = """Associate Engineer, Bioprocess Development (fictional sample posting)
SKILLS
Python, cell culture, bioreactors, design of experiments (DOE), GMP, statistical analysis, technology transfer, SQL
EXPERIENCE
Support upstream process development, document work under GMP, analyze data and present results.
"""

docs = PreparedDocuments(resumes=[ExtractedDocument(text=RESUME, source_name="sample_resume.txt", media_type="text/plain")],
                         job_description=ExtractedDocument(text=JOB, source_name="sample_job.txt", media_type="text/plain"),
                         resume_label="sample_resume.txt", input_mode="pasted_text", warnings=[])
out = Path(sys.argv[1] if len(sys.argv) > 1 else "premium_report_sample.pdf")
out.write_bytes(generate_premium_report_for_documents(
    docs, AnalysisMode.SKILLS_FOCUSED,
    sample_notice="SAMPLE: generated from a fictional résumé (Sam Placeholder) and a fictional job posting. Not a real person."))
print(out)
