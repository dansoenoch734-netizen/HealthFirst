import math

MAX_ACCEPTABLE_ACCURACY_M = 50.0  # Readings above 50m are flagged as Low Accuracy


def haversine_distance_m(lat1, lng1, lat2, lng2):
    """Calculate great-circle distance in meters between two WGS84 points."""
    r = 6371000.0  # Earth mean radius in meters
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dlambda = math.radians(float(lng2) - float(lng1))

    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * r * math.asin(math.sqrt(a))


def verify_attendance_location(
    captured_lat,
    captured_lng,
    accuracy_m,
    client,
    max_accuracy_m=MAX_ACCEPTABLE_ACCURACY_M,
):
    """
    Evaluate captured caregiver coordinates against the client's registered residence.
    Returns (verification_status, distance_m).
    """
    if captured_lat is None or captured_lng is None:
        return "Unverified", None

    if accuracy_m is None or float(accuracy_m) > max_accuracy_m:
        distance_m = None
        if client.residence_lat is not None and client.residence_lng is not None:
            distance_m = round(
                haversine_distance_m(
                    captured_lat,
                    captured_lng,
                    client.residence_lat,
                    client.residence_lng,
                ),
                1,
            )
        return "Low Accuracy", distance_m

    if client.residence_lat is None or client.residence_lng is None:
        return "Unverified", None

    distance_m = round(
        haversine_distance_m(
            captured_lat,
            captured_lng,
            client.residence_lat,
            client.residence_lng,
        ),
        1,
    )
    radius_m = float(client.geofence_radius_m or 150)

    if distance_m <= radius_m:
        return "Verified", distance_m
    return "Off-Site", distance_m