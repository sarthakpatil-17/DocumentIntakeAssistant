export default function DocumentPreview({ document }) {
    const hasDocument =
      document && document.trim().length > 0;
  
  
    return (
      <section className="flex min-h-[430px] flex-1 flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-[0_8px_30px_rgb(15,23,42,0.04)]">
  
        {/* ================================================= */}
        {/* Header */}
        {/* ================================================= */}
  
        <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
  
          <div className="flex items-center gap-3">
  
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-100">
  
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
              >
                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                <path d="M14 2v6h6" />
                <path d="M8 13h8" />
                <path d="M8 17h6" />
              </svg>
  
            </div>
  
  
            <div>
  
              <h2 className="text-sm font-bold text-slate-900">
                Draft Document
              </h2>
  
              <p className="text-[11px] text-slate-400">
                Live preview
              </p>
  
            </div>
  
          </div>
  
  
          {hasDocument && (
            <div className="flex items-center gap-1.5 rounded-full bg-emerald-50 px-2.5 py-1 text-[10px] font-semibold text-emerald-600">
  
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
  
              Updated
  
            </div>
          )}
  
        </div>
  
  
        {/* ================================================= */}
        {/* Document */}
        {/* ================================================= */}
  
        <div className="min-h-0 flex-1 overflow-y-auto bg-slate-50/60 p-4 sm:p-5">
  
          {!hasDocument ? (
  
            <div className="flex h-full min-h-[300px] items-center justify-center">
  
              <div className="max-w-xs text-center">
  
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white text-slate-300">
  
                  <svg
                    width="21"
                    height="21"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                  >
                    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                    <path d="M14 2v6h6" />
                  </svg>
  
                </div>
  
  
                <p className="mt-4 text-sm font-semibold text-slate-600">
                  Your document will appear here
                </p>
  
                <p className="mt-1 text-xs leading-5 text-slate-400">
                  As you confirm information, the draft will update
                  automatically.
                </p>
  
              </div>
  
            </div>
  
          ) : (
  
            <article className="mx-auto max-w-2xl overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
  
              {/* Paper top */}
  
              <div className="h-1 bg-slate-900" />
  
  
              <div className="p-6 sm:p-8">
  
                <DocumentContent document={document} />
  
              </div>
  
            </article>
  
          )}
  
        </div>
  
      </section>
    );
  }
  
  
  /* ========================================================= */
  /* Markdown renderer */
  /* ========================================================= */
  
  function DocumentContent({ document }) {
    const lines = document.split("\n");
  
  
    return (
      <div className="space-y-2 text-sm leading-6 text-slate-700">
  
        {lines.map((line, index) => {
  
          const trimmedLine = line.trim();
  
  
          if (!trimmedLine) {
            return (
              <div
                key={index}
                className="h-2"
              />
            );
          }
  
  
          // H1
  
          if (trimmedLine.startsWith("# ")) {
            return (
              <h1
                key={index}
                className="mb-5 text-xl font-bold tracking-tight text-slate-950"
              >
                {trimmedLine.substring(2)}
              </h1>
            );
          }
  
  
          // H2
  
          if (trimmedLine.startsWith("## ")) {
            return (
              <h2
                key={index}
                className="mt-6 border-b border-slate-100 pb-2 text-xs font-bold uppercase tracking-[0.12em] text-slate-900"
              >
                {trimmedLine.substring(3)}
              </h2>
            );
          }
  
  
          // Bold-only line
  
          if (
            trimmedLine.startsWith("**") &&
            trimmedLine.endsWith("**")
          ) {
            return (
              <p
                key={index}
                className="rounded-lg bg-slate-50 px-3 py-2 text-xs font-bold text-slate-600"
              >
                {trimmedLine.substring(
                  2,
                  trimmedLine.length - 2
                )}
              </p>
            );
          }
  
  
          // Bullet
  
          if (trimmedLine.startsWith("- ")) {
            return (
              <div
                key={index}
                className="ml-3 flex gap-2"
              >
                <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-slate-400" />
  
                <span>
                  <FormattedLine
                    text={trimmedLine.substring(2)}
                  />
                </span>
  
              </div>
            );
          }
  
  
          // Italic
  
          if (
            trimmedLine.startsWith("_") &&
            trimmedLine.endsWith("_")
          ) {
            return (
              <p
                key={index}
                className="text-xs italic text-slate-400"
              >
                {trimmedLine.substring(
                  1,
                  trimmedLine.length - 1
                )}
              </p>
            );
          }
  
  
          return (
            <p key={index}>
              <FormattedLine text={trimmedLine} />
            </p>
          );
  
        })}
  
      </div>
    );
  }
  
  
  /* ========================================================= */
  /* Bold text parser */
  /* ========================================================= */
  
  function FormattedLine({ text }) {
    const parts = text.split("**");
  
  
    return (
      <>
        {parts.map((part, index) =>
          index % 2 === 1 ? (
            <strong
              key={index}
              className="font-semibold text-slate-900"
            >
              {part}
            </strong>
          ) : (
            part
          )
        )}
      </>
    );
  }