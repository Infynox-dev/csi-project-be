"""The registration PDF is a real multi-page print, not a screenshot."""

import subprocess
import tempfile

from app.kalamela.print_form import registration_pdf_filename, render_registration_pdf


def _text(pdf: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(pdf)
        handle.flush()
        return subprocess.check_output(["pdftotext", "-layout", handle.name, "-"], text=True)


def test_registration_pdf_prints_district_rows_and_page_numbers():
    people = [
        {
            "participant_name": f"Participant {index}",
            "participant_chest_number": str(100 + index),
            "participant_unit": "Kumplampoika",
        }
        for index in range(1, 46)
    ]
    pdf = render_registration_pdf({
        "district_name": "Kumpalampoika",
        "total_amount_to_pay": 3400,
        "payment": {"created_on": "2026-12-16T10:00:00"},
        "individual_event_participations": {"Solo Eastern Jr Boys": people},
        "group_event_participations": {
            "Group Song": {
                "Vechoochira": [
                    {"participant_name": "Anu Thomas", "participant_chest_number": "GS-3"},
                    {"participant_name": "Beena Paul", "participant_chest_number": "GS-3"},
                ]
            }
        },
    })

    assert pdf.startswith(b"%PDF")
    assert registration_pdf_filename("Kumpalampoika") == "kumpalampoika-kalamela-registration.pdf"
    text = _text(pdf)
    assert "Kumpalampoika" in text
    assert "Rs.3400" in text
    assert "16 Dec 2026" in text
    assert "Participant 45" in text
    assert "Anu Thomas" in text
    assert "GS-3" in text
    assert "Page 1 of" in text
    assert "Page 2 of" in text
    assert "District Chairman Signature" in text
