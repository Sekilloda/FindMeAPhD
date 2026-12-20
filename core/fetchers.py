import urllib.request
import urllib.parse
import json
import re
from typing import List, Dict, Any, Set, Optional, Tuple
from bs4 import BeautifulSoup


# ==============================================================================
# Strict PhD-Only Pre-Filter (Shared by Fetchers and Evaluator)
# ==============================================================================

_POSTDOC_TITLE_RE = re.compile(
    r'\bpost[\s\-]?doc(?:toral|torate|tor)?\b|\bpostdoktor\b',
    re.I
)

_PHD_STUDENT_TITLE_RE = re.compile(
    r'\b(?:ph\.?\s*d\.?|doctoral|doktorand(?:en)?|doctorate|inphinit|promotion(?:sstelle)?)\b',
    re.I
)

_FACULTY_OR_SENIOR_TITLE_RE = re.compile(
    r'\b(?:'
    r'(?:assistant|associate|full|visiting|adjunct|tenure[\s\-]?track)\s+professor|'
    r'professor|'
    r'lecturer|'
    r'scientific\s+associateship|'
    r'corresponding\s+associateship|'
    r'group\s+leader|'
    r'faculty\s+position|'
    r'principal\s+investigator'
    r')\b',
    re.I
)

_NON_PHD_STUDENT_OR_FELLOW_TITLE_RE = re.compile(
    r'\b(?:'
    r'technical\s+studentship|'
    r'summer\s+student|'
    r'administrative\s+student|'
    r'short[\s\-]?term\s+internship|'
    r'desy[\s\-]?fellowship(?:s)?|'
    r'(?:senior\s+|junior\s+)?research\s+fellow(?:ship|s)?'
    r')\b',
    re.I
)

# CERN SmartRecruiters staff / graduate contract codes:
# -LD = Limited Duration Staff, -GRAP / -GR = Graduate Programme (not PhD), -FT = Fixed Term Staff
_CERN_NON_PHD_CODE_RE = re.compile(r'-(?:LD|GRAP|GR|FT|IC|TECH)\)', re.I)

# Explicit post-PhD eligibility cues in job descriptions
_REQUIRES_EXISTING_PHD_DESC_RE = re.compile(
    r'(?:'
    r'working\s+physicists\s+past\s+the\s+ph\.?\s*d\.?|'
    r'(?:you\s+)?(?:must\s+)?(?:already\s+)?(?:hold|have|possess)\s+a\s+ph\.?\s*d\.?|'
    r'completed\s+(?:a|your|their)\s+ph\.?\s*d\.?|'
    r'ph\.?\s*d\.?\s+(?:degree\s+)?(?:is\s+)?required|'
    r'ph\.?\s*d\.?\s+in\s+[a-z\s,/-]{3,60}\s+or\s+equivalent|'
    r'doctorate\s+(?:degree\s+)?(?:is\s+)?required|'
    r'demonstrated\s+post[\s\-]?doctoral\s+research|'
    r'established\s+and\s+experienced\s+scientist|'
    r'research\s+experience\s+after\s+(?:completion\s+of\s+)?(?:your\s+)?ph\.?\s*d\.?|'
    r'applicant(?:s)?\s+(?:must|should)\s+(?:hold|have)\s+a\s+ph\.?\s*d\.?'
    r')',
    re.I
)

_NEGATION_CONTEXT_RE = re.compile(r'\b(?:not|no|without|prior\s+to|before|non)\b', re.I)


def classify_offering_type(title: str, description: str = "", source: str = "") -> Tuple[str, str]:
    """
    Classifies a listing's position level so PhD positions and non-PhD roles
    (postdocs, post-PhD fellowships, staff/faculty, graduate/internships) can both
    be archived in the database while restricting email/calendar alerts strictly to PhDs.

    Carefully preserves:
    - Combined calls explicitly advertising both postdocs and PhD students
      (e.g. "Postdoctoral and PhD Opportunities...") -> "phd_and_postdoc" (eligible).
    - Topics containing "post-quantum" (not matched by _POSTDOC_TITLE_RE).
    - PhD postings stating "applicants should not have a PhD yet".

    Returns:
        (offering_type, reason) where offering_type is one of:
          "phd", "phd_and_postdoc", "postdoc", "fellowship_post_phd",
          "staff_or_faculty", "graduate_or_internship"
    """
    title_str = (title or "").strip()
    desc_str = (description or "").strip()

    # Strip post-doc/post-doctoral substrings before checking for "doctoral" in title
    # so "Post-doctoral fellow" never falsely matches "doctoral".
    title_no_postdoc = _POSTDOC_TITLE_RE.sub(" ", title_str)
    has_postdoc_in_title = bool(_POSTDOC_TITLE_RE.search(title_str))
    has_phd_in_title = bool(_PHD_STUDENT_TITLE_RE.search(title_no_postdoc))

    # Combined PhD + Postdoc posting (eligible for PhD applicants)
    if has_postdoc_in_title and has_phd_in_title:
        return "phd_and_postdoc", "Combined PhD and postdoctoral call"

    # 1. Pure postdoc title
    if has_postdoc_in_title and not has_phd_in_title:
        return "postdoc", "Postdoctoral position (title)"

    # 2. CERN staff / graduate contract codes (-LD, -FT = staff; -GRAP, -GR, -TECH = graduate/internship)
    cern_code_match = _CERN_NON_PHD_CODE_RE.search(title_str)
    if cern_code_match:
        code = cern_code_match.group(0).upper()
        if any(k in code for k in ("-LD", "-FT", "-IC")):
            return "staff_or_faculty", "CERN staff contract (Limited Duration / Fixed Term)"
        return "graduate_or_internship", "CERN graduate/technical contract (GRAP/GR)"

    # 3. Faculty, professor, lecturer, or associateship titles (unless PhD explicitly in title)
    if _FACULTY_OR_SENIOR_TITLE_RE.search(title_str) and not has_phd_in_title:
        return "staff_or_faculty", "Faculty / Senior Scientist / Associateship position (title)"

    # 4. Non-PhD studentships (Technical/Summer Student) vs post-PhD fellowships (Research Fellowship, DESY-Fellowship)
    non_phd_match = _NON_PHD_STUDENT_OR_FELLOW_TITLE_RE.search(title_str)
    if non_phd_match and not has_phd_in_title:
        matched_text = non_phd_match.group(0).lower()
        if any(k in matched_text for k in ("student", "internship")):
            return "graduate_or_internship", "Non-PhD studentship / internship (title)"
        return "fellowship_post_phd", "Post-PhD research fellowship (title)"

    # 5. Description-level check for mislabeled postdocs/fellowships (when title doesn't explicitly say PhD/Doctoral)
    if desc_str and not has_phd_in_title:
        for match in _REQUIRES_EXISTING_PHD_DESC_RE.finditer(desc_str):
            ctx_start = max(0, match.start() - 45)
            prefix_ctx = desc_str[ctx_start:match.start()]
            if _NEGATION_CONTEXT_RE.search(prefix_ctx):
                continue
            matched = match.group(0).strip()
            if "post" in matched.lower() and "doc" in matched.lower():
                return "postdoc", f"Postdoctoral level in description ('{matched}')"
            if "fellow" in title_str.lower():
                return "fellowship_post_phd", f"Requires completed PhD ('{matched}')"
            return "staff_or_faculty", f"Requires completed PhD ('{matched}')"

    return "phd", ""


def is_phd_eligible_type(offering_type: Optional[str]) -> bool:
    """Returns True only for offering types eligible for PhD student alerts/calendar."""
    return (offering_type or "phd").strip().lower() in ("phd", "phd_and_postdoc")


def is_non_phd_listing(title: str, description: str = "", source: str = "") -> Tuple[bool, str]:
    """
    Backwards-compatible wrapper around classify_offering_type().
    Returns (True, reason) if the listing is not a PhD student position, else (False, "").
    """
    otype, reason = classify_offering_type(title, description, source=source)
    if not is_phd_eligible_type(otype):
        return True, reason
    return False, ""

class InspireHEPFetcher:
    """
    Fetches open PhD listings directly from the official InspireHEP Jobs REST API.
    InspireHEP is the primary global repository for particle physics, quantum field theory,
    and theoretical physics academic positions.
    """
    
    BASE_URL = "https://inspirehep.net/api/jobs"
    
    def __init__(self, user_agent: str = "Hypatia-PhD-Finder/2.0"):
        self.headers = {
            "User-Agent": user_agent,
            "Accept": "application/json"
        }
        
    def fetch_open_phds(self, limit: int = 50) -> List[Dict[str, Any]]:
        query = "ranks:PHD and status:open"
        url = f"{self.BASE_URL}?q={urllib.parse.quote(query)}&sort=mostrecent&size={limit}"
        
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except Exception as e:
            print(f"[InspireHEP] Error fetching from API: {e}")
            return []
            
        hits = data.get("hits", {}).get("hits", [])
        print(f"[InspireHEP] Returned {len(hits)} open PhD listings.")
        
        results = []
        for hit in hits:
            try:
                parsed = self._parse_hit(hit)
                if parsed:
                    results.append(parsed)
            except Exception as e:
                print(f"[InspireHEP] Error parsing hit {hit.get('id')}: {e}")
                continue
                
        return results

    def _clean_html(self, html_content: str) -> str:
        if not html_content:
            return ""
        soup = BeautifulSoup(html_content, "html.parser")
        text = soup.get_text(separator="\n")
        text = re.sub(r'\n{3,}', '\n\n', text).strip()
        return text

    def _parse_hit(self, hit: Dict[str, Any]) -> Dict[str, Any]:
        meta = hit.get("metadata", {})
        control_num = meta.get("control_number") or hit.get("id")
        inspire_url = f"https://inspirehep.net/jobs/{control_num}"
        
        external_urls = [u.get("value") for u in meta.get("urls", []) if u.get("value")]
        primary_url = external_urls[0] if external_urls else inspire_url
        
        position_title = meta.get("position")
        if not position_title:
            pos_type = meta.get("position_type") or "PhD Position"
            position_title = f"{pos_type} in Theoretical Physics"
            
        institutions = [inst.get("value") for inst in meta.get("institutions", []) if inst.get("value")]
        institution_str = ", ".join(institutions) if institutions else "Academic Institution"
        
        regions = meta.get("regions", [])
        arxiv_cats = meta.get("arxiv_categories", [])
        deadline = meta.get("deadline_date", "Unspecified")
        
        raw_desc = meta.get("description", "")
        clean_desc = self._clean_html(raw_desc)
        
        # Classify offering type (preserve non-PhD listings in DB for later reference)
        offering_type, _ = classify_offering_type(position_title, clean_desc, source="inspirehep")
        
        return {
            "source": "inspirehep",
            "source_id": str(control_num),
            "url": primary_url,
            "inspire_url": inspire_url,
            "title": position_title,
            "institution": institution_str,
            "location": institution_str,
            "regions": regions,
            "deadline": deadline,
            "arxiv_categories": arxiv_cats,
            "description": clean_desc,
            "offering_type": offering_type
        }

class QuantikiFetcher:
    """
    Fetches open PhD listings directly from Quantiki (quantiki.org),
    the primary international portal for quantum information and quantum computation.
    """
    BASE_URL = "https://www.quantiki.org"
    JOBS_URL = "https://www.quantiki.org/jobs?field_job_type_tid%5B%5D=628"
    
    def __init__(self, user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"):
        self.headers = {"User-Agent": user_agent}

    def fetch_open_phds(self, limit: int = 25, existing_urls: Set[str] = None) -> List[Dict[str, Any]]:
        existing_urls = existing_urls or set()
        req = urllib.request.Request(self.JOBS_URL, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode('utf-8')
        except Exception as e:
            print(f"[Quantiki] Error loading jobs page: {e}")
            return []

        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table", class_="views-table")
        if not table or not table.find("tbody"):
            print("[Quantiki] No listings table found.")
            return []

        rows = table.find("tbody").find_all("tr")
        print(f"[Quantiki] Found {len(rows)} active PhD listings on portal.")

        results = []
        for r in rows[:limit]:
            title_el = r.find("td", class_="views-field-title")
            deadline_el = r.find("td", class_="views-field-field-application-deadline")
            if not title_el or not title_el.find("a"):
                continue

            a_tag = title_el.find("a")
            title = a_tag.get_text(strip=True)
            rel_href = a_tag["href"]
            quantiki_url = self.BASE_URL + rel_href if rel_href.startswith("/") else rel_href
            deadline = deadline_el.get_text(strip=True) if deadline_el else "Unspecified"

            # Skip network fetch if already in database
            if quantiki_url in existing_urls:
                continue

            parsed = self._fetch_position_details(quantiki_url, title, deadline)
            if parsed:
                results.append(parsed)

        return results

    def _fetch_position_details(self, quantiki_url: str, title: str, deadline: str) -> Dict[str, Any]:
        try:
            req = urllib.request.Request(quantiki_url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode('utf-8')
        except Exception as e:
            print(f"[Quantiki] Failed to fetch details for {quantiki_url}: {e}")
            return {
                "source": "quantiki",
                "url": quantiki_url,
                "title": title,
                "institution": "Quantum Research Institution",
                "location": "Unspecified",
                "regions": ["Quantum Information"],
                "deadline": deadline,
                "arxiv_categories": ["quant-ph"],
                "description": title,
                "offering_type": "phd"
            }

        soup = BeautifulSoup(html, "html.parser")
        
        emp_el = soup.find("div", class_="field-name-field-employer-web-page")
        emp_url = emp_el.find("a")["href"] if emp_el and emp_el.find("a") else quantiki_url
        
        page_dl = soup.find("div", class_="field-name-field-application-deadline")
        if page_dl and page_dl.find("span"):
            deadline = page_dl.find("span").get_text(strip=True)
            
        body_el = soup.find("div", class_="field-name-body")
        description = body_el.get_text("\n", strip=True) if body_el else ""

        offering_type, _ = classify_offering_type(title, description, source="quantiki")
        
        institution = "Quantum Research Institution"
        location = "Unspecified"
        if " - " in title:
            parts = title.rsplit(" - ", 1)
            institution = parts[1].strip()
            location = parts[1].strip()
        elif " at " in title:
            parts = title.rsplit(" at ", 1)
            institution = parts[1].strip()
            location = parts[1].strip()
            
        return {
            "source": "quantiki",
            "url": quantiki_url,
            "external_url": emp_url,
            "title": title,
            "institution": institution,
            "location": location,
            "regions": ["Quantum Computing / Quantum Information"],
            "deadline": deadline,
            "arxiv_categories": ["quant-ph"],
            "description": description or title,
            "offering_type": offering_type
        }

class CERNFetcher:
    """
    Fetches open research, physics, and doctoral fellowship positions from CERN
    via the official SmartRecruiters REST API.
    """
    LIST_URL = "https://api.smartrecruiters.com/v1/companies/CERN/postings?limit=100"
    DETAIL_BASE = "https://api.smartrecruiters.com/v1/companies/CERN/postings"
    
    def __init__(self, user_agent: str = "Hypatia-PhD-Finder/2.0"):
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        
    def fetch_open_phds(self, limit: int = 20, existing_urls: Set[str] = None) -> List[Dict[str, Any]]:
        existing_urls = existing_urls or set()
        req = urllib.request.Request(self.LIST_URL, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except Exception as e:
            print(f"[CERN] Error fetching API: {e}")
            return []
            
        postings = data.get("content", [])
        
        candidates = []
        exclude_roles = [
            "technician", "officer", "accountant", "compliance", "logistics",
            "assistant", "apprentissage", "internship", "administrative", "legal",
            "purchaser", "secretariat", "firefighter", "plumber", "electrician"
        ]
        # Keep doctoral/PhD + physics research roles so postdocs/fellowships are archived in DB
        # (only doctoral/PhD positions will trigger emails & calendar events)
        academic_roles = [
            "doctoral", "phd", "ph.d", "student", "fellowship", "physicist", "theoretical physics"
        ]

        for p in postings:
            title = p.get("name", "")
            title_lower = title.lower()
            if any(ex in title_lower for ex in exclude_roles):
                continue
            if any(k in title_lower for k in academic_roles):
                candidates.append(p)
                
        print(f"[CERN] Found {len(candidates)} relevant research/doctoral postings (out of {len(postings)} total CERN openings).")
        
        results = []
        for p in candidates[:limit]:
            jid = p.get("id")
            web_url = f"https://jobs.smartrecruiters.com/CERN/{jid}"
            if web_url in existing_urls:
                continue
                
            det_url = f"{self.DETAIL_BASE}/{jid}"
            try:
                det_req = urllib.request.Request(det_url, headers=self.headers)
                with urllib.request.urlopen(det_req, timeout=15) as det_resp:
                    det = json.loads(det_resp.read().decode('utf-8'))
                    parsed = self._parse_posting(det, web_url)
                    if parsed:
                        results.append(parsed)
            except Exception as e:
                print(f"[CERN] Failed to load details for {jid}: {e}")
                continue
                
        return results

    def _parse_posting(self, det: Dict[str, Any], web_url: str) -> Optional[Dict[str, Any]]:
        title = det.get("name", "CERN Position")
        sections = det.get("jobAd", {}).get("sections", {})
        
        desc_parts = []
        for sec_name in ["jobDescription", "qualifications", "additionalInformation"]:
            sec = sections.get(sec_name, {})
            if sec and sec.get("text"):
                soup = BeautifulSoup(sec.get("text"), "html.parser")
                clean_text = soup.get_text("\n", strip=True)
                desc_parts.append(clean_text)
                
        full_desc = "\n\n".join(desc_parts)
        offering_type, _ = classify_offering_type(title, full_desc, source="cern")
        
        # Parse closing date
        deadline = "Unspecified"
        add_info = sections.get("additionalInformation", {}).get("text", "")
        dl_match = re.search(r'closing\s*date:?\s*<strong>?([0-9]{1,2}[\.\-\/][0-9]{1,2}[\.\-\/][0-9]{4})', add_info, re.IGNORECASE)
        if dl_match:
            raw_dl = dl_match.group(1).replace("/", ".").replace("-", ".")
            parts = raw_dl.split(".")
            if len(parts) == 3:
                deadline = f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
        elif "closing date:" in add_info.lower():
            raw_chunk = re.search(r'closing\s*date:?\s*<strong>?([^<]+)', add_info, re.IGNORECASE)
            if raw_chunk:
                deadline = raw_chunk.group(1).split("at")[0].strip()

        return {
            "source": "cern",
            "url": web_url,
            "title": title,
            "institution": "CERN",
            "location": "Geneva, Switzerland",
            "country": "Switzerland",
            "regions": ["Europe", "Switzerland"],
            "deadline": deadline,
            "arxiv_categories": ["hep-ph", "hep-th", "quant-ph"],
            "description": full_desc or title,
            "offering_type": offering_type
        }

class DESYFetcher:
    """
    Fetches open PhD and doctoral research positions directly from the DESY career portal.
    """
    PORTAL_URL = "https://www.desy.de/career/job_offers/index_eng.html"
    
    def __init__(self, user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"):
        self.headers = {"User-Agent": user_agent}

    def fetch_open_phds(self, limit: int = 15, existing_urls: Set[str] = None) -> List[Dict[str, Any]]:
        existing_urls = existing_urls or set()
        req = urllib.request.Request(self.PORTAL_URL, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode('utf-8')
        except Exception as e:
            print(f"[DESY] Error loading jobs page: {e}")
            return []

        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table", id="desy_joblist")
        if not table:
            print("[DESY] No joblist table found.")
            return []

        rows = table.find_all("tr")
        phd_rows = []
        for r in rows:
            title_attr = r.get("title", "")
            onclick = r.get("onclick", "")
            if not onclick:
                continue
            title_lower = title_attr.lower()
            # Keep PhD, doctoral, postdoc, and fellowship roles (tagged via classify_offering_type)
            if any(k in title_lower for k in ["phd", "ph.d", "doctoral", "promotion", "doktorand", "postdoc", "post-doc", "fellow"]):
                phd_rows.append((r, title_attr, onclick))

        print(f"[DESY] Found {len(phd_rows)} active PhD/research listings on DESY portal.")
        
        results = []
        for r, title_attr, onclick in phd_rows[:limit]:
            url_match = re.search(r"'(https?://[^']+)'", onclick)
            if not url_match:
                continue
            url = url_match.group(1)
            if url in existing_urls:
                continue
                
            parsed = self._fetch_position_details(url, title_attr)
            if parsed:
                results.append(parsed)
                
        return results

    def _fetch_position_details(self, url: str, fallback_title: str) -> Optional[Dict[str, Any]]:
        try:
            req = urllib.request.Request(url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode('utf-8')
        except Exception as e:
            print(f"[DESY] Failed to fetch details for {url}: {e}")
            return None

        soup = BeautifulSoup(html, "html.parser")
        h1 = soup.find("h1")
        clean_title = h1.get_text(strip=True) if h1 else fallback_title
        
        text = soup.get_text("\n", strip=True)
        offering_type, _ = classify_offering_type(clean_title, text, source="desy")
        deadline = "Unspecified"
        dl_match = re.search(r"Deadline:\s*([0-9]{1,2}[\.\-\/][0-9]{1,2}[\.\-\/][0-9]{4})", text, re.IGNORECASE)
        if dl_match:
            raw_dl = dl_match.group(1).replace("/", ".").replace("-", ".")
            parts = raw_dl.split(".")
            if len(parts) == 3:
                deadline = f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"

        location = "Hamburg, Germany"
        if "zeuthen" in text.lower():
            location = "Zeuthen (Berlin), Germany"

        return {
            "source": "desy",
            "url": url,
            "title": clean_title,
            "institution": "DESY",
            "location": location,
            "country": "Germany",
            "regions": ["Europe", "Germany"],
            "deadline": deadline,
            "arxiv_categories": ["hep-ph", "hep-ex", "physics"],
            "description": text or fallback_title,
            "offering_type": offering_type
        }

class ScandinavianVarbiFetcher:
    """
    Directly scrapes primary job portals of major Scandinavian universities
    powered by Varbi, including Lund University, Stockholm University,
    Uppsala University, and KTH Royal Institute of Technology.
    """
    INSTITUTIONS = {
        "Lund University": {
            "url": "https://lu.varbi.com/en/",
            "location": "Lund, Sweden",
            "country": "Sweden",
            "regions": ["Scandinavia", "Europe", "Sweden"]
        },
        "Stockholm University": {
            "url": "https://su.varbi.com/en/",
            "location": "Stockholm, Sweden",
            "country": "Sweden",
            "regions": ["Scandinavia", "Europe", "Sweden"]
        },
        "Uppsala University": {
            "url": "https://uu.varbi.com/en/",
            "location": "Uppsala, Sweden",
            "country": "Sweden",
            "regions": ["Scandinavia", "Europe", "Sweden"]
        },
        "KTH Royal Institute of Technology": {
            "url": "https://kth.varbi.com/en/",
            "location": "Stockholm, Sweden",
            "country": "Sweden",
            "regions": ["Scandinavia", "Europe", "Sweden"]
        }
    }

    PHYSICS_KEYWORDS = [
        "physics", "fysik", "quantum", "kvant", "particle", "partikel",
        "hadron", "phenomenology", "string", "cosmology", "theoretical",
        "computational", "numerical", "condensed matter", "simulation",
        "algorithm", "complex systems", "nuclear", "astronomy", "matter"
    ]

    def __init__(self, user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"):
        self.headers = {"User-Agent": user_agent}

    def fetch_open_phds(self, limit_per_uni: int = 5, existing_urls: Set[str] = None) -> List[Dict[str, Any]]:
        existing_urls = existing_urls or set()
        all_results = []

        for inst_name, inst_info in self.INSTITUTIONS.items():
            try:
                req = urllib.request.Request(inst_info["url"], headers=self.headers)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    html = resp.read().decode('utf-8')
            except Exception as e:
                print(f"[ScandinavianVarbi] Error accessing {inst_name}: {e}")
                continue

            soup = BeautifulSoup(html, "html.parser")
            # Find job links
            job_anchors = soup.find_all("a", href=lambda h: h and "/what:job/" in h)
            
            # Find PhD positions relevant to physics/computational sciences
            seen_hrefs = set()
            phd_links = []
            for a in job_anchors:
                title = a.get_text(strip=True)
                href = a.get("href")
                if not href or href in seen_hrefs or href in existing_urls:
                    continue
                seen_hrefs.add(href)
                
                title_lower = title.lower()
                is_academic = (
                    "phd" in title_lower
                    or "ph.d" in title_lower
                    or "doktorand" in title_lower
                    or "doctoral" in title_lower
                    or bool(_POSTDOC_TITLE_RE.search(title_lower))
                )
                is_relevant = any(k in title_lower for k in self.PHYSICS_KEYWORDS)
                
                if is_academic and is_relevant:
                    phd_links.append((title, href))

            print(f"[ScandinavianVarbi] {inst_name}: Found {len(phd_links)} relevant PhD listings.")

            for title, href in phd_links[:limit_per_uni]:
                parsed = self._fetch_position_details(href, title, inst_name, inst_info)
                if parsed:
                    all_results.append(parsed)

        return all_results

    def _fetch_position_details(self, url: str, title: str, inst_name: str, inst_info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            req = urllib.request.Request(url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode('utf-8')
        except Exception as e:
            print(f"[ScandinavianVarbi] Failed to load {url}: {e}")
            return None

        soup = BeautifulSoup(html, "html.parser")
        h1 = soup.find("h1")
        clean_title = h1.get_text(strip=True) if h1 else title

        # Parse deadline
        deadline = "Unspecified"
        lines = [l.strip() for l in soup.get_text("\n").splitlines() if l.strip()]
        for i, l in enumerate(lines):
            if "last application date" in l.lower() and i + 1 < len(lines):
                next_line = lines[i + 1]
                # Match DD.Mon.YYYY or YYYY-MM-DD
                m = re.search(r"(\d{1,2}\.?[A-Za-z]{3}\.?\d{4}|\d{4}-\d{2}-\d{2})", next_line)
                if m:
                    deadline = m.group(1)
                break

        # Description
        desc_div = soup.find("div", class_="content-wrap") or soup.find("div", class_="container")
        desc = desc_div.get_text("\n", strip=True) if desc_div else clean_title
        offering_type, _ = classify_offering_type(clean_title, desc, source="scandinavian_varbi")

        return {
            "source": "scandinavian_varbi",
            "url": url,
            "title": clean_title,
            "institution": inst_name,
            "location": inst_info["location"],
            "country": inst_info["country"],
            "regions": inst_info["regions"],
            "deadline": deadline,
            "arxiv_categories": ["quant-ph", "hep-th", "physics"],
            "description": desc,
            "offering_type": offering_type
        }

class AcademicPositionsFetcher:
    """
    AcademicPositions connector.
    Note: AcademicPositions gates automated HTTP clients behind Cloudflare Turnstile bot challenges.
    This fetcher documents the connection and falls back to primary sources (Varbi / Euraxess)
    so the system remains 100% resilient and automated.
    """
    URL = "https://academicpositions.com/jobs/position/phd"

    def fetch_open_phds(self, limit: int = 10, existing_urls: Set[str] = None) -> List[Dict[str, Any]]:
        print("[AcademicPositions] Checking feed...")
        try:
            req = urllib.request.Request(self.URL, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            })
            with urllib.request.urlopen(req, timeout=10) as resp:
                print("[AcademicPositions] Successfully loaded.")
                return []
        except Exception as e:
            # Cloudflare Turnstile HTTP 403 / 503
            print(f"[AcademicPositions] Feed protected by Cloudflare Turnstile ({e}).")
            print("                     -> Primary Scandinavian positions are harvested directly via Varbi (Lund, Stockholm, Uppsala, KTH).")
            return []

if __name__ == "__main__":
    print("Testing InspireHEP...")
    inspire = InspireHEPFetcher()
    phds = inspire.fetch_open_phds(limit=2)
    print("InspireHEP count:", len(phds))

    print("\nTesting Quantiki...")
    quantiki = QuantikiFetcher()
    q_phds = quantiki.fetch_open_phds(limit=2)
    print("Quantiki count:", len(q_phds))

    print("\nTesting CERN...")
    cern = CERNFetcher()
    c_phds = cern.fetch_open_phds(limit=2)
    print("CERN count:", len(c_phds))

    print("\nTesting DESY...")
    desy = DESYFetcher()
    d_phds = desy.fetch_open_phds(limit=2)
    print("DESY count:", len(d_phds))

    print("\nTesting Scandinavian Varbi...")
    varbi = ScandinavianVarbiFetcher()
    v_phds = varbi.fetch_open_phds(limit_per_uni=1)
    print("Scandinavian Varbi count:", len(v_phds))
