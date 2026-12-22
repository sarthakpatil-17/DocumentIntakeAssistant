const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ||
  (import.meta.env.DEV ? "http://127.0.0.1:8000" : "")
).replace(/\/+$/, "");


/**
 * Send a user message to the legacy Personal Wishes intake endpoint.
 *
 * @param {string} message
 * @param {string|null} sessionId
 * @returns {Promise<Object>}
 */
export async function sendMessage(message, sessionId = null) {
  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/legacy/chat`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "ngrok-skip-browser-warning": "true",
      },
      body: JSON.stringify({
        message,
        session_id: sessionId,
      }),
    });
  } catch {
    throw new Error(
      "Unable to reach the backend server. Please verify the API is online and accessible."
    );
  }

  let data;

  try {
    data = await response.json();
  } catch {
    throw new Error("The server returned an invalid response.");
  }

  if (!response.ok) {
    throw new Error(
      data?.detail || "Unable to communicate with the backend."
    );
  }

  return data;
}
