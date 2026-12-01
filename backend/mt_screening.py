"""AML request contract used for each selected MT field screening call."""
from copy import deepcopy


MT_AML_REQUEST_TEMPLATE = {
    "customerNumber": "",
    "customerType": "",
    "name": "",
    "nameNat": "",
    "listType": "",
    "minimumNameScore": "85",
    "program": "",
    "address": "",
    "city": "",
    "state": "",
    "country": "",
    "idNum": "",
    "channelType": "2",
    "filteredMethod": 3,
    "inOutCheck": 0,
    "branchCode": "",
    "customerPreOrCustomer": "",
    "motherNameEnglish": "",
    "motherNameArabic": "",
    "countryOfBirth": "",
    "dateOfBirth": "",
    "deltaFlag": "",
}

ALTERNATIVE_MT_REQUEST_TEMPLATE = {
    "customerType": "",
    "country": "",
    "city": "",
    "countryOfBirth": "",
    "state": "",
    "idNum": "",
    "dateOfBirth": "",
    "motherNameEnglish": "",
    "motherNameArabic": "",
    "name": "{name}",
    "listType": "",
    "minimumNameScore": "50",
    "filteredMethod": 3,
    "format": "xml",
}


def apply_minimum_score(request: dict, score: int | None) -> dict:
    """Set minimumNameScore, keeping the value type the template uses (string or number)."""
    if score is None:
        return request
    current = request.get("minimumNameScore")
    request["minimumNameScore"] = score if isinstance(current, (int, float)) and not isinstance(current, bool) else str(score)
    return request


def build_mt_aml_request(selected_value: str, minimum_score: int | None = None) -> dict:
    request = deepcopy(MT_AML_REQUEST_TEMPLATE)
    request["name"] = selected_value
    return apply_minimum_score(request, minimum_score)


def build_alternative_mt_aml_request(selected_value: str, template: dict | None = None,
                                     minimum_score: int | None = None) -> dict:
    request = deepcopy(template or ALTERNATIVE_MT_REQUEST_TEMPLATE)

    def replace_name(value):
        if isinstance(value, dict):
            return {key: replace_name(nested) for key, nested in value.items()}
        if isinstance(value, list):
            return [replace_name(item) for item in value]
        if isinstance(value, str):
            return value.replace("{name}", selected_value)
        return value

    request = replace_name(request)
    request["name"] = selected_value
    return apply_minimum_score(request, minimum_score)
