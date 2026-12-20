import os
import json
from typing import Dict, Any
from core.llm_router import LLMRouter
from core.fetchers import classify_offering_type, is_phd_eligible_type

REF_DOC_PATH = os.path.join(os.path.dirname(__file__), '..', 'db', 'reference_document.json')

class OfferingEvaluator:
    """
    Evaluates academic offerings against the user's specific reference document.
    Outputs structured numerical scores (Geography, Academic Fit, Financials), detailed reasoning,
    and position-level classification (PhD vs Postdoc/Fellowship/Staff/Internship).
    Non-PhD positions are still scored and archived in the DB for future reference,
    but marked is_phd_eligible=False so they never trigger email or calendar alerts.
    """
    
    def __init__(self, ref_doc_path: str = REF_DOC_PATH):
        if not os.path.exists(ref_doc_path):
            raise FileNotFoundError(f"Reference document not found at {ref_doc_path}")
        with open(ref_doc_path, 'r', encoding='utf-8') as f:
            self.ref_doc = json.load(f)

    def evaluate(self, offering: Dict[str, Any]) -> Dict[str, Any]:
        """
        Runs deterministic position-level classification and single-swoop LLM evaluation.
        """
        det_type, det_reason = classify_offering_type(
            offering.get("title", ""),
            offering.get("description", ""),
            source=offering.get("source", "")
        )

        prompt = f"""
You are an expert academic advisor evaluating a physics vacancy for a specific candidate.

CANDIDATE PROFILE:
{json.dumps(self.ref_doc, indent=2)}

VACANCY DETAILS:
- Title: {offering.get('title')}
- Institution: {offering.get('institution')}
- Location / Regions: {offering.get('location')} | {offering.get('regions')}
- ArXiv Categories: {offering.get('arxiv_categories')}
- Application Deadline: {offering.get('deadline')}
- URL: {offering.get('url')}
- Description:
{offering.get('description')[:4000]}

SCORING RULES (Strict 0.0 - 10.0 scale):
0. Position Level Classification (CRITICAL — CHECK FIRST):
   - Classify `position_level` strictly as one of:
     * `"phd"`: PhD / Doctoral Student position where the candidate enrolls in and earns a PhD degree.
     * `"phd_and_postdoc"`: Combined call explicitly advertising BOTH PhD student AND postdoctoral openings.
     * `"postdoc"`: Postdoctoral researcher / associate / fellow requiring a completed PhD.
     * `"fellowship_post_phd"`: Research fellowship requiring an already-completed PhD (e.g., CERN Research Fellowship, DESY Fellowship, AI-Native Physicist Fellowship).
     * `"staff_or_faculty"`: Staff scientist, Limited Duration staff (`-LD`), Scientific/Corresponding Associateship, Assistant/Associate Professor, Lecturer, Group Leader.
     * `"graduate_or_internship"`: Non-PhD graduate job (`-GRAP`), Technical Studentship, Summer/Winter Student Programme, Summer School, Master's thesis only.
   - Note: Still compute honest Academic Fit, Geography, and Financial scores for non-PhD positions so they can be archived for future reference; do NOT set `disqualified: true` solely for being a postdoc (only disqualify for excluded geography).

1. Geography (score_geography):
   - AUTOMATIC DISQUALIFICATION (0.0): United States, China, India, Middle East, Latin America.
   - TOP PRIORITY (9.5 - 10.0): Scandinavia (Sweden, Denmark, Norway, Finland).
   - VERY HIGH (8.5 - 9.4): Switzerland, Germany, Netherlands, France, Austria, other EU/EEA nations (candidate has Spanish/EU citizenship, so no visa barriers).
   - ACCEPTABLE (7.0 - 8.4): Canada, Australia, South Africa.
   - OTHERS: < 5.0.

2. Academic Fit (score_academic):
   - PERFECT/DIRECT FIT (9.0 - 10.0): Quantum computation / information applied to particle physics / QCD, or QCD phenomenology (Lund string model, hadronization, parton showers, quantum algorithms/witness circuits).
   - STRONG FIT (8.0 - 8.9): Theoretical quantum information / quantum computing, or theoretical particle physics (hep-ph, hep-th, hadron physics). Computational or analytical is great.
   - MODERATE FIT (6.0 - 7.9): General theoretical physics, astroparticle/neutrino physics, or experimental particle physics with heavy simulation/algorithm development.
   - LOW FIT (< 6.0): Unrelated experimental work or outside quantum/particle theory.

3. Financials (score_financial):
   - Candidate requires minimum stipend > 2,000 EUR/month net (or equivalent) in the EU.
   - Scandinavia, Switzerland, Netherlands, Germany, Austria, Belgium typically guarantee salaries well above this (€2,500 - €4,500/month equivalent). Score 8.5 - 10.0.
   - If description states a stipend under €2,000/month, score < 6.0.
   - If funding is unknown or standard EU, score 7.0 - 8.0.

4. Total Score (total_score):
   - Weighted: (0.45 * score_academic) + (0.35 * score_geography) + (0.20 * score_financial).
   - If disqualified by geography, total_score MUST be 0.0.

OUTPUT FORMAT:
Respond strictly with a single valid JSON object with these exact keys:
{{
  "position_level": "phd" | "phd_and_postdoc" | "postdoc" | "fellowship_post_phd" | "staff_or_faculty" | "graduate_or_internship",
  "score_geography": float,
  "score_academic": float,
  "score_financial": float,
  "total_score": float,
  "disqualified": bool,
  "disqualification_reason": string or null,
  "topics_mentioned": list of strings,
  "compensation_detected": string or null,
  "evaluation_summary": string
}}
"""
        response = LLMRouter.get_completion(
            prompt=prompt,
            system_prompt="You are a concise academic evaluator. Keep internal reasoning under 150 words and output ONLY the valid JSON object.",
            task_type="fast",
            json_mode=True,
            max_tokens=3500
        )
        
        try:
            cleaned = response.strip()
            if "```json" in cleaned:
                cleaned = cleaned.split("```json", 1)[1].split("```", 1)[0]
            elif "```" in cleaned:
                cleaned = cleaned.split("```", 1)[1].split("```", 1)[0]
            elif "{" in cleaned and "}" in cleaned:
                start = cleaned.find("{")
                end = cleaned.rfind("}") + 1
                cleaned = cleaned[start:end]
            data = json.loads(cleaned.strip())

            # Combine deterministic classifier and LLM position_level:
            # If EITHER identifies the listing as non-PhD, treat it as non-PhD (archive only, no alerts).
            llm_level = str(data.get("position_level", "phd")).strip().lower()
            if not is_phd_eligible_type(det_type):
                final_type = det_type
            elif llm_level and not is_phd_eligible_type(llm_level):
                final_type = llm_level
            elif det_type == "phd_and_postdoc" or llm_level == "phd_and_postdoc":
                final_type = "phd_and_postdoc"
            else:
                final_type = "phd"

            data["position_level"] = final_type
            data["offering_type"] = final_type
            data["is_phd_eligible"] = is_phd_eligible_type(final_type)

            if data.get("disqualified", False):
                data["total_score"] = 0.0

            return data
        except Exception as e:
            print(f"[Evaluator] Failed to parse evaluation JSON: {e}\nRaw response:\n{response}")
            return {
                "position_level": det_type,
                "offering_type": det_type,
                "is_phd_eligible": is_phd_eligible_type(det_type),
                "score_geography": 0.0,
                "score_academic": 0.0,
                "score_financial": 0.0,
                "total_score": 0.0,
                "disqualified": False,
                "disqualification_reason": f"Parsing error: {e}",
                "topics_mentioned": [],
                "compensation_detected": None,
                "evaluation_summary": "Evaluation parsing failed."
            }
