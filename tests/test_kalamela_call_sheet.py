"""Kalamela call sheet identifies performers by chest number only."""

from openpyxl import load_workbook

from app.common.exporter import export_kalamela_call_sheet


def test_call_sheet_omits_code_number():
    blob = export_kalamela_call_sheet(
        group_participations={
            "Group Song": {
                "Punnackad": [
                    {"participant_chest_number": "GS-2", "participant_id": 7950},
                ]
            }
        },
        individual_participations={
            "Monoact": [
                {"participant_chest_number": "105", "participant_id": 8032},
            ]
        },
    )

    sheet = load_workbook(blob).active
    values = [cell.value for row in sheet.iter_rows() for cell in row]
    assert "Code Number" not in values
    assert 7950 not in values
    assert 8032 not in values
    assert "GS-2" in values
    assert "105" in values
    header_rows = [
        [cell.value for cell in row]
        for row in sheet.iter_rows(max_col=6)
        if row[0].value == "No."
    ]
    assert header_rows == [
        ["No.", "Chest Number", "Signature", "Start Time", "End Time", "Remarks"],
        ["No.", "Chest Number", "Signature", "Start Time", "End Time", "Remarks"],
    ]
    assert sheet["G1"].value is None
