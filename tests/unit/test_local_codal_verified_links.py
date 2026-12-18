from datetime import date
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"scripts"))
from import_local_codal_verified_links import issuer, norm, page_notice, url_token


@pytest.mark.parametrize("url",[
    "https://codal.ir.evil.example/Reports/Decision.aspx?LetterSerial=abcdef",
    "https://codal.ir@other.example/Reports/Decision.aspx?LetterSerial=abcdef",
    "http://codal.ir/Reports/Decision.aspx?LetterSerial=abcdef",
    "https://codal.ir/Reports/Other.aspx?LetterSerial=abcdef",
    "/Reports/Decision.aspx?LetterSerial=abcdef&LetterSerial=123456",
])
def test_forbidden_or_ambiguous_official_link(url):
    assert url_token(url) == (None,None)


def test_pdf_excel_and_html_share_exact_token_not_case_folded():
    urls = (
        "/Reports/Decision.aspx?LetterSerial=AbCdEf%3d",
        "https://codal.ir/DownloadFile.aspx?hs=AbCdEf%3D",
        "https://excel.codal.ir/service/Excel/GetAll/AbCdEf%3d/0",
    )
    assert {url_token(url)[1] for url in urls} == {"AbCdEf="}


def test_aligned_stamp_and_persian_identity_and_retention_of_unverified_coverage():
    evidence={"start":"2026-12-04","end":"2026-12-06","page":1,"sha256":"a"*64}
    raw={"PublishDateTime":"1405/09/15 08:20:14","SentDateTime":"1405/09/15 08:19:30","LetterCode":"notice"}
    row=(1651161,"ticker","company","title","2026-12-06","/Reports/Decision.aspx?LetterSerial=abcdef",
         "/Reports/Attachment.aspx?LetterSerial=abcdef","","",json.dumps(raw))
    result=page_notice(row,evidence)
    assert result["tracing_no"]=="1651161"
    assert result["gregorian_date"]==date(2026,12,6)
    assert result["date_publish"]=="1405-09-15"
    assert json.loads(result["raw_json"])["temce_source"]["window_complete"] is False
    assert norm("\u0641\u0648\u0644\u0627\u062f") == norm("\u0641\u0648\u200c\u0644\u0627\u062f")
    assert issuer("\u0634\u0631\u06a9\u062a ticker") == "ticker"


def test_reject_cross_link_between_reports():
    row=(1,"ticker","company","title","2026-12-06","/Reports/Decision.aspx?LetterSerial=abcdef",
         "/Reports/Attachment.aspx?LetterSerial=123456","","",json.dumps({"PublishDateTime":"1405/09/15 00:00:00"}))
    with pytest.raises(ValueError,match="different_serial"):
        page_notice(row,{})


def test_historical_issuer_needs_three_serials_and_no_conflicting_id():
    from import_local_codal_verified_links import previous_codal_aliases

    class Cursor:
        def __init__(self, rows):
            self.rows=rows
        def execute(self, *args):
            pass
        def __iter__(self):
            return iter(self.rows)

    code='34144395039913458'
    other='37281199178613855'
    key=('ticker','fullissuer')
    candidates=[(code,None,'ticker','full issuer',
                 '/Reports/Decision.aspx?LetterSerial=abcdef'+str(i)) for i in range(3)]
    known={code:('ticker','IRO1ABCD0001')}
    ticker={'ticker':{code}}
    assert previous_codal_aliases(Cursor(candidates),{key},known,ticker)=={key:((code,'ticker'),3)}
    assert previous_codal_aliases(Cursor(candidates[:2]),{key},known,ticker)=={}
    conflict=[(code,other,*row[2:]) for row in candidates]
    assert previous_codal_aliases(Cursor(conflict),{key},known,ticker)=={}
