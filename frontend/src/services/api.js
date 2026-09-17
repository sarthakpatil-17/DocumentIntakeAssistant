const API_BASE_URL = "http://127.0.0.1:8000";


/**
 * Send a user message to the Document Intake Assistant backend.
 *
 * @param {string} message
 * @param {string|null} sessionId
 * @returns {Promise<Object>}
 */
export async function sendMessage(message, sessionId = null) {
  const response = await fetch(`${API_BASE_URL}/chat`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      message,
      session_id: sessionId,
    }),
  });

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