from pathlib import Path
import pytest
from assistant.db.store import Store
from assistant.review import example_project, read_project, render_report, list_projects

def test_review_is_selected_and_readonly(tmp_path):
    path=tmp_path/"study.db"
    s=Store(path)
    a=s.create_project("First")
    s.insert_turn(question_group_id=a["group"]["id"],kind="note",status="success",user_text="</script><img src=x onerror=alert(1)>")
    b=s.create_project("Second")
    s.insert_turn(question_group_id=b["group"]["id"],kind="note",status="success",user_text="PRIVATE OTHER PROJECT")
    s.close()
    original=path.read_bytes()
    p=read_project(path,a["id"])
    assert len(p["turns"])==1
    assert path.read_bytes()==original
    assert len(list_projects(path))==2
    with pytest.raises(ValueError):
        read_project(path,"missing")
    output=tmp_path/"review.html"
    render_report(p,output)
    html=output.read_text(encoding="utf-8")
    assert "PRIVATE OTHER PROJECT" not in html
    assert "</script><img src=x" not in html
    assert "\\u003c/script" in html
    with pytest.raises(FileExistsError):
        render_report(p,output)

def test_example_has_two_groups():
    p=example_project()
    assert p["demo"] is True
    assert len(p["groups"])==2
    assert len(p["turns"])==4
