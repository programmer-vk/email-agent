"""The JEV question set: one request per thread, all questions answered in parallel.

Each question is narrow (one factor). Plain code in policy.py combines the answers.
State fields are referenced in backticks, e.g. `latest_message`.
"""

INTENTS: dict[str, str] = {
    "thank_you": "Sender mainly thanks the user or appreciates something; no new request",
    "acknowledgement": "Sender confirms receipt, says noted / OK / will do; no new request",
    "meeting_request": "Asks to set up a new meeting, call or appointment",
    "meeting_change": "Reschedules, cancels or changes an existing meeting",
    "question": "Asks the user for information, an answer or an opinion",
    "action_request": "Asks the user to do, send, review or prepare something",
    "approval_needed": "Asks the user to approve, sign or sign off on something",
    "follow_up_reminder": "Chases an earlier email, a pending item or an unanswered request",
    "complaint": "Expresses dissatisfaction or reports a problem the user should handle",
    "invoice_payment": "About an invoice, payment, refund or billing",
    "legal_contract": "About a contract, agreement, terms or a legal matter",
    "hr_personal": "HR matter (job, salary, leave) or a personal/private topic",
    "sales_pitch": "Unsolicited offer selling a product or service, cold outreach",
    "newsletter_notification": "Newsletter, digest, alert, receipt, OTP or other automated notification",
    "other": "None of the above",
}

URGENCY_LEVELS = [
    "No time pressure: informational, nothing is waiting on the user",
    "A reply is expected within the next few days",
    "A reply is expected today, or there is a deadline today",
    "The sender is blocked or waiting right now, a deadline is within hours, or it is an escalation",
]


def build_questions() -> dict:
    from typesafe_sdk import Choice, Noul, Score

    return {
        "needs_reply": Noul(
            instructions="Does `latest_message` expect a reply or an action from `user`?",
            criteria={
                "true": "A person is asking, requesting, proposing or waiting for something from the user",
                "false": "Informational, automated, or the conversation is complete; nothing is expected",
            },
        ),
        "is_automated": Noul(
            instructions=(
                "Is `latest_message` an automated, bulk or marketing email (newsletter, notification, "
                "receipt, OTP, promotion) rather than written personally to `user`? Use `signals` as hints."
            ),
        ),
        "intent": Choice(
            instructions="What is the main intent of `latest_message` towards `user`?",
            criteria=INTENTS,
        ),
        "intent_fits": Noul(
            instructions=(
                "Does `latest_message` clearly fit one of these categories: "
                + ", ".join(k.replace("_", " ") for k in INTENTS if k != "other")
                + "?"
            ),
        ),
        "urgency": Score(
            instructions="How urgent is a reply from `user` to `latest_message`?",
            criteria=URGENCY_LEVELS,
        ),
        "sensitive": Noul(
            instructions=(
                "Does `latest_message` ask `user` personally to decide, pay, sign, agree to terms, or share "
                "private information (money, contracts, legal, HR, passwords, ID documents)?"
            ),
            criteria={
                "true": "The user must personally handle a payment, contract, legal/HR matter or private data",
                "false": "Ordinary request, or a newsletter/notification/promotion that merely mentions such topics",
            },
        ),
        "simple_reply_ok": Noul(
            instructions=(
                "Could a short polite reply to `latest_message` be written without needing any facts, "
                "decisions or commitments from `user`?"
            ),
        ),
        "needs_attachment": Noul(
            instructions="Does replying to `latest_message` require reading or sending an attachment?",
        ),
    }
