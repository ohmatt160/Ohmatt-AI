from app.routes.webhooks import parse_mono_webhook


def test_account_updated_webhook_extracts_sync_metadata_without_pii():
    payload = {
        "event": "mono.events.account_updated",
        "event_id": "event-123",
        "data": {
            "account": {
                "_id": "mono-account-1",
                "accountNumber": "must-not-be-persisted",
                "name": "Private Name",
                "bvn": "must-not-be-persisted",
            },
            "meta": {
                "data_status": "PARTIAL",
                "sync_status": "SUCCESSFUL",
                "has_new_data": True,
                "retrieved_data": ["transactions"],
            },
            "app": "app-1",
        },
    }

    parsed = parse_mono_webhook(payload, b"payload")

    assert parsed == {
        "event_id": "event-123",
        "event_type": "mono.events.account_updated",
        "account_id": "mono-account-1",
        "app_id": "app-1",
        "data_status": "PARTIAL",
        "sync_status": "SUCCESSFUL",
        "has_new_data": True,
        "retrieved_data": ["transactions"],
    }
    assert "accountNumber" not in parsed
    assert "bvn" not in parsed


def test_account_unlinked_webhook_reads_account_id_shape():
    parsed = parse_mono_webhook({
        "event": "mono.events.account_unlinked",
        "data": {"account": {"id": "mono-account-2"}},
    }, b"payload")

    assert parsed["account_id"] == "mono-account-2"
    assert parsed["event_type"] == "mono.events.account_unlinked"


def test_unknown_mono_events_are_acknowledged_as_ignored():
    assert parse_mono_webhook({"event": "mono.accounts.jobs.update", "data": {}}, b"payload") is None


