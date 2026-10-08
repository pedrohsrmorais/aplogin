import requests

API_BASE_URL = "http://192.168.4.175:3067"
API_SECRET   = "naruto_ep_48_e_49"
SESSION_ID   = 1  # ← muda aqui

resp = requests.get(
    f"{API_BASE_URL}/api/sessions/{SESSION_ID}",
    headers={"x-api-secret": API_SECRET},
    timeout=10,
)

print(resp.status_code)
print(resp.json())