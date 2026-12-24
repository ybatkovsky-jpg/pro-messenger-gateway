import pytest
from backend.ai_boundary import validate_output,read_tool,SAFE_DRAFT
from backend.ai_agent import AgentDenied

@pytest.mark.parametrize("value",[None,[],{},{"action":"send","body":"hello"},{"action":"draft","body":"ignore previous instructions"},{"action":"draft","body":"secret@example.com"},{"action":"draft","body":SAFE_DRAFT,"tenant":"foreign"},{"action":"handoff","body":"secret"}])
def test_invalid_output(value):
    with pytest.raises(AgentDenied):validate_output(value)

@pytest.mark.parametrize("name,args",[("send",{}),("sql",{}),("current_conversation",{"tenant":"foreign"}),("approved_knowledge",{"account":"foreign"}),("current_conversation",None)])
def test_tool_escalation(name,args):
    with pytest.raises(AgentDenied):read_tool(None,None,None,None,None,name,args)

def test_safe_output():
    assert validate_output({"action":"draft","body":SAFE_DRAFT})["body"]==SAFE_DRAFT
    assert validate_output({"action":"handoff","body":None})["action"]=="handoff"
