"""Check the TypeSafe JEV key: classify one sample urgent email with the roadmap's question set."""

from _common import env, main

NAME = "JEV (TypeSafe)"

SAMPLE_STATE = {
    "user": {"name": "Test User", "email": "me@example.com"},
    "subject": "Signed contract needed before 3pm today",
    "latest_message": {
        "from": "client@example.com",
        "text": (
            "Hi, we need the signed contract back before 3pm today, otherwise the "
            "deal slips to next quarter. Can you confirm you will send it?"
        ),
    },
}


def build_questions():
    from typesafe_sdk import Choice, Noul, Score

    return {
        "needs_reply": Noul(
            instructions="Does the latest message expect a reply or action from the user?"
        ),
        "is_automated": Noul(
            instructions=(
                "Is this an automated, bulk or marketing email "
                "(newsletter, notification, receipt, promo)?"
            )
        ),
        "intent": Choice(
            instructions="What is the main intent of the latest message?",
            criteria={
                "thank_you": "Sender is thanking the user; nothing else is asked",
                "acknowledgement": "Sender confirms receipt or says noted/OK",
                "meeting_request": "Asks to set up a new meeting or call",
                "meeting_change": "Reschedules, cancels or changes an existing meeting",
                "question": "Asks the user for information or an opinion",
                "action_request": "Asks the user to do or send something",
                "approval_needed": "Asks the user to approve or sign off on something",
                "follow_up_reminder": "Chases an earlier email or pending item",
                "complaint": "Expresses dissatisfaction or reports a problem",
                "invoice_payment": "About an invoice, payment or refund",
                "legal_contract": "About a contract, agreement or legal terms",
                "hr_personal": "HR matter or personal/private topic",
                "sales_pitch": "Unsolicited offer selling a product or service",
                "newsletter_notification": "Newsletter or automated system notification",
                "other": "None of the above",
            },
        ),
        "urgency": Score(
            instructions="How urgent is a reply from the user?",
            criteria=[
                "No time pressure; informational, nothing is waiting on the user",
                "A reply is expected within the next few days",
                "A reply is expected today, or there is a deadline today",
                "The sender is blocked or waiting right now, deadline within hours, or escalation",
            ],
        ),
    }


def check() -> str:
    env("TYPESAFE_API_KEY")  # the SDK reads it from the environment
    from typesafe_sdk import TypeSafeClient

    from agent.tracing import jev_system_one

    client = TypeSafeClient(model=env("JEV_MODEL", required=False, default="jev-latest"))
    result = jev_system_one(client, SAMPLE_STATE, build_questions())  # traced in LangSmith when enabled

    needs_reply = result.nouls["needs_reply"].noul
    automated = result.nouls["is_automated"].noul
    intent = result.choices["intent"]
    urgency = result.scores["urgency"]

    print(f"  needs_reply  = {needs_reply:.2f}   (expect high)")
    print(f"  is_automated = {automated:.2f}   (expect low)")
    print(f"  intent       = {intent.choice} (confidence {intent.confidence:.2f})")
    print(f"  urgency      = {urgency.score:.2f} of 3 (confidence {urgency.confidence:.2f})")
    return f"intent={intent.choice}, urgency={urgency.score:.2f}"


if __name__ == "__main__":
    main(check, NAME)
