from decimal import Decimal


def ratio(numerator, denominator):
    return None if not denominator else Decimal(numerator) * 100 / Decimal(denominator)


def promotion_roi(actual_profit, baseline_profit, investment):
    return ratio(actual_profit - baseline_profit, investment)


def store_metrics(available, listed, brand_facings, total_facings, passed, checks):
    return {
        "osa": ratio(available, listed), "oos": ratio(listed - available, listed),
        "sos": ratio(brand_facings, total_facings), "perfect_store": ratio(passed, checks),
    }
