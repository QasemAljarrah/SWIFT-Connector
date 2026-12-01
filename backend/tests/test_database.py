from backend.database import classify_result, extract_detections


def test_detection_adapter_extracts_watchlist_candidates():
    body = {"status": "OK", "result": {"matches": [
        {"matchedEntity": "Jane Doe", "watchlistId": "WL-1", "matchScore": 91.5,
         "matchingEvidence": {"name": "JANE DOE"}}
    ]}}
    records = extract_detections(body)
    assert len(records) == 1
    assert records[0]["watchlistId"] == "WL-1"
    assert classify_result(200, body, records) == "HIT"


def test_result_statuses_cover_clear_hit_and_error():
    assert classify_result(200, {"status": "CLEAR"}, []) == "CLEAR"
    assert classify_result(200, {"resultStatus": "HIT"}, []) == "HIT"
    assert classify_result(200, {"screeningStatus": "ERROR"}, []) == "ERROR"
    assert classify_result(500, {"status": "CLEAR"}, []) == "ERROR"


def test_xml_alternative_response_extracts_status_and_detection():
    xml = """<Response><Status>HIT</Status><Matches><Match><MatchedEntity>Jane Doe</MatchedEntity><WatchlistId>WL-2</WatchlistId><MatchScore>92.1</MatchScore><Evidence>Exact name</Evidence></Match></Matches></Response>"""
    detections = extract_detections(xml)
    assert len(detections) == 1
    assert detections[0]["MatchedEntity"] == "Jane Doe"
    assert classify_result(200, xml, detections) == "HIT"
