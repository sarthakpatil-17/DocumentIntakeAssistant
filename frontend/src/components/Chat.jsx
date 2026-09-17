import { useEffect, useRef, useState } from "react";

import { sendMessage } from "../services/api";


export default function Chat({
  sessionId,
  onSessionUpdate,
  onDataUpdate,
  resetSignal,
}) {
  const [messages, setMessages] = useState([]);

  const [input, setInput] = useState("");

  const [loading, setLoading] = useState(false);

  const [error, setError] = useState("");

  const messagesEndRef = useRef(null);

  const inputRef = useRef(null);


  // ---------------------------------------------------------
  // Reset conversation
  // ---------------------------------------------------------

  useEffect(() => {
    setMessages([]);
    setInput("");
    setLoading(false);
    setError("");
  }, [resetSignal]);


  // ---------------------------------------------------------
  // Auto-scroll to latest message
  // ---------------------------------------------------------

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({
      behavior: "smooth",
    });
  }, [messages, loading]);


  // ---------------------------------------------------------
  // Send message
  // ---------------------------------------------------------

  const handleSubmit = async (event) => {
    event.preventDefault();

    const message = input.trim();

    if (!message || loading) {
      return;
    }

    setError("");

    setMessages((previousMessages) => [
      ...previousMessages,
      {
        role: "user",
        content: message,
      },
    ]);

    setInput("");

    setLoading(true);

    try {
      const data = await sendMessage(
        message,
        sessionId
      );

      if (data.session_id) {
        onSessionUpdate(data.session_id);
      }

      onDataUpdate({
        state: data.state,
        document: data.document,
      });

      setMessages((previousMessages) => [
        ...previousMessages,
        {
          role: "assistant",
          content: data.assistant_message,
        },
      ]);

    } catch (err) {
      const errorMessage =
        err instanceof Error
          ? err.message
          : "Something went wrong while communicating with the server.";

      setError(errorMessage);

    } finally {
      setLoading(false);

      setTimeout(() => {
        inputRef.current?.focus();
      }, 50);
    }
  };


  // ---------------------------------------------------------
  // Keyboard handling
  // ---------------------------------------------------------

  const handleKeyDown = (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();

      handleSubmit(event);
    }
  };


  // ---------------------------------------------------------
  // UI
  // ---------------------------------------------------------

  return (
    <section className="flex h-full min-h-[680px] flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-[0_8px_30px_rgb(15,23,42,0.04)]">

      {/* ================================================= */}
      {/* Chat header */}
      {/* ================================================= */}

      <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">

        <div className="flex items-center gap-3">

          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-900 text-white">

            <svg
              width="19"
              height="19"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
            >
              <path d="M21 11.5a8.4 8.4 0 0 1-9 8.5 9.5 9.5 0 0 1-4-.9L3 21l1.7-4.1A8.4 8.4 0 0 1 3 12.5 8.4 8.4 0 0 1 12 4a8.4 8.4 0 0 1 9 7.5Z" />
            </svg>

          </div>


          <div>

            <h2 className="text-sm font-bold text-slate-900">
              Intake Assistant
            </h2>

            <div className="mt-0.5 flex items-center gap-1.5 text-xs text-slate-400">

              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />

              Ready to help

            </div>

          </div>

        </div>


        <div className="rounded-lg bg-slate-50 px-2.5 py-1.5 text-[11px] font-medium text-slate-400">
          Gemini AI
        </div>

      </div>


      {/* ================================================= */}
      {/* Messages */}
      {/* ================================================= */}

      <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">

        {messages.length === 0 ? (

          <div className="flex min-h-[510px] items-center justify-center">

            <div className="w-full max-w-md text-center">

              <div className="mx-auto mb-5 flex h-16 w-16 items-center justify-center rounded-2xl bg-slate-900 text-white shadow-lg shadow-slate-900/10">

                <svg
                  width="28"
                  height="28"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.6"
                >
                  <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                  <path d="M14 2v6h6" />
                  <path d="M8 13h8" />
                  <path d="M8 17h5" />
                </svg>

              </div>


              <h3 className="text-lg font-bold text-slate-900">
                Welcome
              </h3>

              <p className="mx-auto mt-2 max-w-sm text-sm leading-6 text-slate-500">
                I'll guide you through the information needed
                for your fictional Personal Wishes Document.
              </p>


              <div className="mt-6 rounded-2xl border border-slate-200 bg-slate-50 p-4 text-left">

                <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Getting started
                </p>

                <p className="mt-2 text-sm font-medium text-slate-700">
                  What is your full name?
                </p>

                <p className="mt-1 text-xs leading-5 text-slate-400">
                  You can also provide several pieces of information
                  in a single answer.
                </p>

              </div>

            </div>

          </div>

        ) : (

          <div className="space-y-5">

            {messages.map((message, index) => {

              const isUser = message.role === "user";

              return (
                <div
                  key={`${message.role}-${index}`}
                  className={`flex gap-3 ${
                    isUser
                      ? "justify-end"
                      : "justify-start"
                  }`}
                >

                  {!isUser && (
                    <div className="mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-900 text-white">

                      <svg
                        width="15"
                        height="15"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2"
                      >
                        <path d="M12 3v18" />
                        <path d="M3 12h18" />
                      </svg>

                    </div>
                  )}


                  <div
                    className={`max-w-[82%] sm:max-w-[76%] ${
                      isUser
                        ? "items-end"
                        : "items-start"
                    }`}
                  >

                    <div
                      className={`mb-1.5 px-1 text-[10px] font-bold uppercase tracking-wider ${
                        isUser
                          ? "text-right text-slate-400"
                          : "text-slate-400"
                      }`}
                    >
                      {isUser ? "You" : "Assistant"}
                    </div>


                    <div
                      className={`rounded-2xl px-4 py-3 text-sm leading-6 ${
                        isUser
                          ? "rounded-br-md bg-slate-900 text-white shadow-sm"
                          : "rounded-bl-md border border-slate-200 bg-white text-slate-700 shadow-sm"
                      }`}
                    >
                      {message.content}
                    </div>

                  </div>

                </div>
              );
            })}


            {/* Loading */}

            {loading && (
              <div className="flex gap-3">

                <div className="mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-900 text-white">

                  <svg
                    width="15"
                    height="15"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                  >
                    <path d="M12 3v18" />
                    <path d="M3 12h18" />
                  </svg>

                </div>


                <div>

                  <div className="mb-1.5 px-1 text-[10px] font-bold uppercase tracking-wider text-slate-400">
                    Assistant
                  </div>


                  <div className="flex items-center gap-1.5 rounded-2xl rounded-bl-md border border-slate-200 bg-white px-4 py-3 shadow-sm">

                    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400 [animation-delay:-0.3s]" />

                    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400 [animation-delay:-0.15s]" />

                    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400" />

                  </div>

                </div>

              </div>
            )}


            <div ref={messagesEndRef} />

          </div>
        )}

      </div>


      {/* ================================================= */}
      {/* Error */}
      {/* ================================================= */}

      {error && (
        <div className="mx-4 mb-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">

          <div className="flex gap-2">

            <span className="font-bold">
              Error
            </span>

            <span>
              {error}
            </span>

          </div>

        </div>
      )}


      {/* ================================================= */}
      {/* Input */}
      {/* ================================================= */}

      <div className="border-t border-slate-100 bg-slate-50/50 p-4">

        <form onSubmit={handleSubmit}>

          <div className="flex items-end gap-2 rounded-2xl border border-slate-200 bg-white p-2 shadow-sm transition focus-within:border-slate-300 focus-within:ring-4 focus-within:ring-slate-100">

            <textarea
              ref={inputRef}
              value={input}
              onChange={(event) =>
                setInput(event.target.value)
              }
              onKeyDown={handleKeyDown}
              placeholder="Type your answer..."
              rows={1}
              disabled={loading}
              className="max-h-28 min-h-[42px] flex-1 resize-none bg-transparent px-3 py-2 text-sm text-slate-900 outline-none placeholder:text-slate-400 disabled:cursor-not-allowed"
            />


            <button
              type="submit"
              disabled={loading || !input.trim()}
              className="flex h-10 shrink-0 items-center gap-2 rounded-xl bg-slate-900 px-4 text-sm font-semibold text-white transition hover:bg-slate-700 active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-30"
            >

              <span className="hidden sm:inline">
                Send
              </span>

              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              >
                <path d="M22 2 11 13" />
                <path d="m22 2-7 20-4-9-9-4Z" />
              </svg>

            </button>

          </div>


          <p className="mt-2 px-1 text-[10px] text-slate-400">
            Press Enter to send · Shift + Enter for a new line
          </p>

        </form>

      </div>

    </section>
  );
}