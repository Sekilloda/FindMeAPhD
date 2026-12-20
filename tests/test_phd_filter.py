import os
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)

from core.fetchers import classify_offering_type, is_non_phd_listing, is_phd_eligible_type
from core.evaluator import OfferingEvaluator
from core.notifier import Notifier
from core.calendar_sync import CalendarSync


class TestPhDClassificationAndArchive(unittest.TestCase):
    """
    Tests classification of PhD vs non-PhD positions and verifies that non-PhD
    positions are preserved & scored for future reference while never triggering
    emails or Google Calendar events.
    """

    def test_classifies_postdocs_and_hyphenated_variants(self):
        cases = [
            ("Postdoctoral research associate in theoretical particle physics", "PhD required", "desy", "postdoc"),
            ("Post-doctoral fellow in Physics; Nanofocused X-ray Diffraction", "", "scandinavian_varbi", "postdoc"),
            ("Post-doctoral fellows in Astrophysics", "", "scandinavian_varbi", "postdoc"),
            ("Postdoctoral Researcher in Laser-Plasma Acceleration", "", "desy", "postdoc"),
            ("Postdoctoral Associate, Experimental Quantum Science", "", "quantiki", "postdoc"),
            ("Post-doc in Lattice QCD", "", "inspirehep", "postdoc"),
            ("Postdoktor i teoretisk fysik", "", "scandinavian_varbi", "postdoc"),
        ]
        for title, desc, source, expected_type in cases:
            with self.subTest(title=title):
                otype, reason = classify_offering_type(title, desc, source=source)
                self.assertEqual(otype, expected_type)
                self.assertFalse(is_phd_eligible_type(otype))
                self.assertTrue(bool(reason))

    def test_classifies_cern_and_other_non_phd_programs(self):
        cases = [
            ("Research Fellowship: Theoretical Physics", "You have a PhD in theoretical physics.", "cern", "fellowship_post_phd"),
            ("DESY-Fellowships in Photon Science", "", "desy", "fellowship_post_phd"),
            ("Research Fellow Positions at Korea Institute for Advanced Study", "", "quantiki", "fellowship_post_phd"),
            ("AI-Native Physicist Fellowship", "Working physicists past the PhD: senior postdocs, research scientists.", "inspirehep", "fellowship_post_phd"),
            ("Theoretical Physicist (TH-SP-2026-68-LD)", "Limited Duration staff", "cern", "staff_or_faculty"),
            ("Scientific Associateship (Theoretical Physics)", "Established scientist", "cern", "staff_or_faculty"),
            ("Corresponding Associateship (Theoretical Physics)", "", "cern", "staff_or_faculty"),
            ("Assistant Professor in Quantum Information Science", "", "quantiki", "staff_or_faculty"),
            ("Event Reconstruction Physicist (EP-FCC-2026-166-GRAP)", "Graduate Programme", "cern", "graduate_or_internship"),
            ("Applied Physicist for Vacuum Simulations (TE-VSC-VSM-2026-189-GRAP)", "", "cern", "graduate_or_internship"),
            ("Technical Studentship - Applied Physics 2027-2", "", "cern", "graduate_or_internship"),
            ("CERN Summer Student Programme 2027", "", "cern", "graduate_or_internship"),
        ]
        for title, desc, source, expected_type in cases:
            with self.subTest(title=title):
                otype, _ = classify_offering_type(title, desc, source=source)
                self.assertEqual(otype, expected_type)
                self.assertFalse(is_phd_eligible_type(otype))

    def test_preserves_genuine_phd_positions_and_edge_cases(self):
        real_phds = [
            ("Doctoral Student Programme 2027-2", "Carry out your doctoral research in collaboration with CERN.", "cern"),
            ("Doctoral student in Electrical Engineering focusing towards post-quantum cryptography", "Including doctoral students and postdoctoral researchers.", "scandinavian_varbi"),
            ("KSETA Europe: PhD positions in theoretical and experimental particle physics", "Applicants should not have a PhD yet.", "inspirehep"),
            ("3 PhD Positions in Hadron Theory", "E13 position (75% of postdoc salary level).", "inspirehep"),
            ("Postdoctoral and PhD Opportunities in Quantum Information Theory - University of Brescia", "Prospective postdoctoral researchers and PhD students.", "quantiki"),
            ("Doctoral INPhINIT fellowships", "Enrol in an official PhD programme.", "inspirehep"),
            ("PhD Fellowships in Mathematical Physics within String and Gauge Theory", "Enroll in a PhD.", "inspirehep"),
            ("Doctoral research associate for BabylAXO detector development", "MSc. degree in Physics. Candidates for thesis research.", "desy"),
            ("Formal cryptographic security proofs in a quantum world", "We are looking for a PhD student.", "quantiki"),
            ("Artificial intelligence for LiquidO: imaging neutrino interactions", "Apply for Physics Research MPhil/PhD.", "inspirehep"),
        ]
        for title, desc, source in real_phds:
            with self.subTest(title=title):
                rejected, reason = is_non_phd_listing(title, desc, source=source)
                self.assertFalse(rejected, f"Falsely flagged genuine PhD '{title}' with reason: {reason}")

    def test_evaluator_scores_postdoc_but_marks_not_phd_eligible(self):
        evaluator = OfferingEvaluator()
        postdoc_offering = {
            "source": "desy",
            "title": "Postdoctoral research associate in theoretical particle physics",
            "institution": "DESY",
            "description": "PhD in theoretical particle physics or equivalent qualification required."
        }
        fake_llm_json = (
            '{"position_level": "postdoc", "score_geography": 9.0, "score_academic": 9.0, '
            '"score_financial": 9.0, "total_score": 9.0, "disqualified": false, '
            '"disqualification_reason": null, "topics_mentioned": ["QCD"], '
            '"compensation_detected": "TVöD E13", "evaluation_summary": "Strong postdoc fit for future reference."}'
        )
        with patch("core.evaluator.LLMRouter.get_completion", return_value=fake_llm_json):
            result = evaluator.evaluate(postdoc_offering)
            # Preserves real score for archive, but marks ineligible for PhD alerts/calendar
            self.assertEqual(result["total_score"], 9.0)
            self.assertEqual(result["offering_type"], "postdoc")
            self.assertFalse(result["is_phd_eligible"])

    def test_notifier_blocks_email_and_calendar_for_postdoc(self):
        postdoc_offering = {
            "id": 70,
            "source": "desy",
            "offering_type": "postdoc",
            "title": "Postdoctoral research associate in theoretical particle physics",
            "institution": "DESY",
            "deadline": "2026-12-20",
            "description": "PhD in theoretical particle physics required."
        }
        evaluation = {
            "total_score": 8.55,
            "offering_type": "postdoc",
            "is_phd_eligible": False
        }
        with patch("core.notifier.Mailer.send_phd_alert") as mock_mail, \
             patch("core.notifier.CalendarSync.sync_offering") as mock_cal, \
             patch("core.notifier.Notifier._append_to_alerts_md") as mock_md:
            Notifier.notify_high_score(postdoc_offering, evaluation)
            mock_mail.assert_not_called()
            mock_cal.assert_not_called()
            mock_md.assert_not_called()

    def test_calendar_sync_blocks_postdoc(self):
        postdoc_offering = {
            "id": 70,
            "source": "desy",
            "offering_type": "postdoc",
            "title": "Postdoctoral research associate in theoretical particle physics",
            "institution": "DESY",
            "deadline": "2026-12-20",
            "description": "PhD required."
        }
        with patch("core.calendar_sync.CalendarSync.get_calendar_service") as mock_svc:
            res = CalendarSync.sync_offering(postdoc_offering)
            self.assertIsNone(res)
            mock_svc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
