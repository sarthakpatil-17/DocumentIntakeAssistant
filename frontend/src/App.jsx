import { useState } from "react";

import Chat from "./components/Chat";
import StatePanel from "./components/StatePanel";
import DocumentPreview from "./components/DocumentPreview";


const initialState = {
  full_name: null,
  home_address: null,
  covers_worldwide_assets: null,
  has_children: null,
  children: [],
  executor: {
    name: null,
    relationship: null,
  },
  specific_gifts: null,
  has_additional_wishes: null,
  additional_wishes: null,
};


export default function App() {
  const [sessionId, setSessionId] = useState(null);

  const [state, setState] = useState(initialState);

  const [document, setDocument] = useState("");

  const [resetSignal, setResetSignal] = useState(0);


  const handleSessionUpdate = (newSessionId) => {
    setSessionId(newSessionId);
  };


  const handleDataUpdate = ({
    state: newState,
    document: newDocument,
  }) => {
    if (newState) {
      setState(newState);
    }

    if (newDocument !== undefined) {
      setDocument(newDocument);
    }
  };


  const handleNewConversation = () => {
    const shouldReset =
      !sessionId ||
      window.confirm(
        "Start a new conversation? Your current intake session will be cleared."
      );

    if (!shouldReset) {
      return;
    }

    setSessionId(null);
    setState(initialState);
    setDocument("");
    setResetSignal((previous) => previous + 1);
  };


  return (
    <div className="min-h-screen bg-[#f7f8fc] text-slate-900">

      {/* ================================================== */}
      {/* Header */}
      {/* ================================================== */}

      <header className="sticky top-0 z-20 border-b border-slate-200/80 bg-white/90 backdrop-blur-xl">

        <div className="mx-auto flex h-[76px] max-w-[1500px] items-center justify-between px-5 sm:px-8">

          {/* Brand */}

          <div className="flex items-center gap-3">

            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-900 text-white shadow-sm">

              <svg
                width="20"
                height="20"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
              >
                <path
                  d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"
                />

                <path d="M14 2v6h6" />

                <path d="M8 13h8" />

                <path d="M8 17h6" />
              </svg>

            </div>


            <div>

              <h1 className="text-base font-bold tracking-tight sm:text-lg">
                Document Intake
              </h1>

              <p className="hidden text-xs text-slate-500 sm:block">
                AI-assisted document preparation
              </p>

            </div>

          </div>


          {/* Header actions */}

          <div className="flex items-center gap-3">

            <div className="hidden items-center gap-2 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-medium text-emerald-700 md:flex">

              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />

              AI Assistant Online

            </div>


            <button
              type="button"
              onClick={handleNewConversation}
              className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-sm font-semibold text-slate-700 shadow-sm transition hover:border-slate-300 hover:bg-slate-50 active:scale-[0.98]"
            >

              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              >
                <path d="M12 5v14" />
                <path d="M5 12h14" />
              </svg>

              <span className="hidden sm:inline">
                New Conversation
              </span>

              <span className="sm:hidden">
                New
              </span>

            </button>

          </div>

        </div>

      </header>


      {/* ================================================== */}
      {/* Main */}
      {/* ================================================== */}

      <main className="mx-auto max-w-[1500px] px-4 py-5 sm:px-6 lg:px-8 lg:py-7">

        {/* Intro */}

        <div className="mb-5">

          <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">

            <div>

              <p className="mb-1 text-xs font-semibold uppercase tracking-[0.16em] text-slate-400">
                Personal Wishes
              </p>

              <h2 className="text-2xl font-bold tracking-tight text-slate-950 sm:text-3xl">
                Let's prepare your document
              </h2>

              <p className="mt-1.5 max-w-2xl text-sm text-slate-500">
                Answer naturally. The assistant will organize your
                information and build a live draft as you go.
              </p>

            </div>


            <div className="hidden text-right sm:block">

              <p className="text-xs font-medium text-slate-400">
                SESSION
              </p>

              <p className="mt-1 font-mono text-xs text-slate-500">
                {sessionId
                  ? `${sessionId.substring(0, 8)}...`
                  : "Not started"}
              </p>

            </div>

          </div>

        </div>


        {/* ================================================= */}
        {/* Workspace */}
        {/* ================================================= */}

        <div className="grid gap-5 xl:grid-cols-[1.12fr_0.88fr]">

          {/* Conversation */}

          <div className="min-h-[680px]">

            <Chat
              sessionId={sessionId}
              onSessionUpdate={handleSessionUpdate}
              onDataUpdate={handleDataUpdate}
              resetSignal={resetSignal}
            />

          </div>


          {/* Right column */}

          <div className="flex min-h-[680px] flex-col gap-5">

            <StatePanel state={state} />

            <DocumentPreview document={document} />

          </div>

        </div>

      </main>

    </div>
  );
}