from parser import Recipient
from templating import TemplateRenderer, write_review

def test_name_is_rendered_everywhere_and_review_is_written(tmp_path):
    rendered = TemplateRenderer("templates").render(Recipient("x@example.edu", "Sample University", "provided"))
    assert "{{UNIVERSITY_NAME}}" not in rendered.text
    assert "{{UNIVERSITY_NAME}}" not in rendered.html
    assert "Sample University" in rendered.text
    write_review([rendered], tmp_path / "review")
    assert (tmp_path / "review" / "review.html").exists()
    assert (tmp_path / "review" / "x_example.edu.txt").exists()
