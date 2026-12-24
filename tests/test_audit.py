from uuid import uuid4
import pytest
from backend.audit import record

@pytest.mark.parametrize("field",["action","result","user","tenant","target_id","request_id"])
def test_invalid_metadata(field):
    marker="SECRET-MUST-NOT-LEAK"
    args=dict(user=uuid4(),tenant=uuid4(),action="message.send",target_id=uuid4(),result="success",request_id=uuid4())
    args[field]=marker
    with pytest.raises(ValueError) as error:
        record(None,**args)
    assert str(error.value)=="invalid audit metadata"
    assert marker not in str(error.value)
