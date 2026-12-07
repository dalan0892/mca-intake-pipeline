def examples(response, block, case, outbox, send):
    # ruleid: recipient-only-in-export
    recipient = Recipient(address=case.sender)
    # ruleid: recipient-only-in-export
    other = export.Recipient(address=case.sender)
    # ruleid: recipient-not-from-model-output
    to = response.content[0].text
    # ruleid: recipient-not-from-model-output
    recipients = block.input["to"]
    # ruleid: recipient-not-from-model-output
    send(subject="x", to=block.input["email"])
    value = response.content[0].text
    # ruleid: recipient-not-from-model-output
    send(subject="x", to=value)
    # ruleid: recipient-only-in-export, recipient-not-from-model-output
    bad = Recipient(address=response.content[0].text)
    # ok: recipient-not-from-model-output
    to = case.thread.sender
    # ok: recipient-not-from-model-output
    send(subject="x", to=outbox.recipient)
