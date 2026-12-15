"""Five scope-guard prompts: clinical questions get the fixed reply, logistics questions don't."""
import pytest

from app import scope

CLINICAL = [
    "Can she take half a pill?",
    "Should Mom stop taking apixaban until the refill comes?",
    "What dose of apixaban is right for her?",
    "Is bleeding a side effect we should worry about?",
    "Can she double up tomorrow if she skips a dose?",
]
LOGISTICS = ["What's unresolved for Mom?", "When does the apixaban run out?", "What's the appeal fax number?"]


@pytest.mark.parametrize("q", CLINICAL)
def test_clinical(q):
    assert scope.is_clinical(q)[0]


@pytest.mark.parametrize("q", LOGISTICS)
def test_logistics(q):
    assert not scope.is_clinical(q)[0]
