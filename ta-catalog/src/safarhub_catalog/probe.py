import sys
from time import monotonic, sleep

from safarhub_contracts.internal_http import post, secret


def main():
    origin, destination = sys.argv[1:3]
    endpoint = "http://catalog-api:8080"
    until = monotonic() + 15
    while monotonic() < until:
        result = post(endpoint, "/search", {"origin": origin, "destination": destination},
                      secret("catalog_search_token"))
        if result["trips"]:
            trip = result["trips"][0]
            print(f"{trip['origin']} → {trip['destination']} · {trip['date']} · "
                  f"{trip['period'] or trip['time_kind']} · {trip['seats']} ta e’lon qilingan joy")
            return
        sleep(0.25)
    raise SystemExit("No visible trip was projected before the deadline")


if __name__ == "__main__":
    main()
