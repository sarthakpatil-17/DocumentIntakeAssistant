const fields = [
    {
      key: "full_name",
      label: "Full Name",
      section: "Personal Information",
    },
    {
      key: "home_address",
      label: "Home Address",
      section: "Personal Information",
    },
    {
      key: "covers_worldwide_assets",
      label: "Worldwide Assets",
      section: "Assets",
    },
    {
      key: "has_children",
      label: "Children",
      section: "Family",
    },
    {
      key: "executor.name",
      label: "Executor",
      section: "Executor",
    },
    {
      key: "executor.relationship",
      label: "Relationship",
      section: "Executor",
    },
    {
      key: "specific_gifts",
      label: "Specific Gifts",
      section: "Gifts",
    },
    {
      key: "has_additional_wishes",
      label: "Additional Wishes",
      section: "Wishes",
    },
  ];
  
  
  export default function StatePanel({ state }) {
    const confirmedFields = fields.filter((field) =>
      isConfirmed(field, state)
    ).length;
  
    const progress = Math.round(
      (confirmedFields / fields.length) * 100
    );
  
  
    return (
      <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-[0_8px_30px_rgb(15,23,42,0.04)]">
  
        {/* ================================================= */}
        {/* Header */}
        {/* ================================================= */}
  
        <div className="border-b border-slate-100 px-5 py-4">
  
          <div className="flex items-start justify-between gap-4">
  
            <div>
  
              <div className="flex items-center gap-2">
  
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-100">
  
                  <svg
                    width="16"
                    height="16"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                  >
                    <path d="M4 6h16" />
                    <path d="M4 12h16" />
                    <path d="M4 18h10" />
                  </svg>
  
                </div>
  
                <h2 className="text-sm font-bold text-slate-900">
                  Information
                </h2>
  
              </div>
  
              <p className="mt-2 text-xs leading-5 text-slate-400">
                Confirmed information collected from your answers.
              </p>
  
            </div>
  
  
            <div className="text-right">
  
              <p className="text-lg font-bold text-slate-900">
                {progress}%
              </p>
  
              <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Complete
              </p>
  
            </div>
  
          </div>
  
  
          {/* Progress */}
  
          <div className="mt-4">
  
            <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
  
              <div
                className="h-full rounded-full bg-slate-900 transition-all duration-500"
                style={{
                  width: `${progress}%`,
                }}
              />
  
            </div>
  
            <p className="mt-2 text-[10px] text-slate-400">
              {confirmedFields} of {fields.length} information items confirmed
            </p>
  
          </div>
  
        </div>
  
  
        {/* ================================================= */}
        {/* Information */}
        {/* ================================================= */}
  
        <div className="divide-y divide-slate-100">
  
          <StateSection
            title="Personal Information"
            icon="user"
          >
  
            <InfoRow
              label="Full Name"
              value={state.full_name}
            />
  
            <InfoRow
              label="Home Address"
              value={state.home_address}
            />
  
          </StateSection>
  
  
          <StateSection
            title="Assets"
            icon="globe"
          >
  
            <InfoRow
              label="Worldwide Assets"
              value={formatBoolean(
                state.covers_worldwide_assets
              )}
            />
  
          </StateSection>
  
  
          <StateSection
            title="Family"
            icon="users"
          >
  
            <InfoRow
              label="Has Children"
              value={formatBoolean(state.has_children)}
            />
  
            <InfoRow
              label="Children"
              value={formatChildren(state)}
            />
  
          </StateSection>
  
  
          <StateSection
            title="Executor"
            icon="shield"
          >
  
            <InfoRow
              label="Name"
              value={state.executor?.name}
            />
  
            <InfoRow
              label="Relationship"
              value={state.executor?.relationship}
            />
  
          </StateSection>
  
  
          <StateSection
            title="Gifts & Wishes"
            icon="gift"
          >
  
            <InfoRow
              label="Specific Gifts"
              value={formatList(state.specific_gifts)}
            />
  
            <InfoRow
              label="Additional Wishes"
              value={formatAdditionalWishes(state)}
            />
  
          </StateSection>
  
        </div>
  
      </section>
    );
  }
  
  
  /* ========================================================= */
  /* Section */
  /* ========================================================= */
  
  function StateSection({
    title,
    icon,
    children,
  }) {
    return (
      <div className="px-5 py-4">
  
        <div className="mb-3 flex items-center gap-2">
  
          <Icon name={icon} />
  
          <h3 className="text-[11px] font-bold uppercase tracking-[0.13em] text-slate-400">
            {title}
          </h3>
  
        </div>
  
        <div className="space-y-2.5">
          {children}
        </div>
  
      </div>
    );
  }
  
  
  /* ========================================================= */
  /* Information row */
  /* ========================================================= */
  
  function InfoRow({ label, value }) {
    const pending =
      value === null ||
      value === undefined ||
      value === "" ||
      value === "Not yet confirmed" ||
      value === "Not yet provided";
  
  
    return (
      <div className="flex items-start justify-between gap-4 rounded-xl px-2 py-1.5 transition hover:bg-slate-50">
  
        <span className="text-xs font-medium text-slate-500">
          {label}
        </span>
  
  
        <div className="flex max-w-[62%] items-start gap-1.5 text-right">
  
          {!pending && (
            <span className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-500" />
          )}
  
          <span
            className={`text-xs leading-5 ${
              pending
                ? "italic text-slate-300"
                : "font-semibold text-slate-800"
            }`}
          >
            {value ?? "Not yet provided"}
          </span>
  
        </div>
  
      </div>
    );
  }
  
  
  /* ========================================================= */
  /* Helpers */
  /* ========================================================= */
  
  function isConfirmed(field, state) {
    if (field.key === "executor.name") {
      return Boolean(state.executor?.name);
    }
  
    if (field.key === "executor.relationship") {
      return Boolean(state.executor?.relationship);
    }
  
    if (field.key === "specific_gifts") {
      return state.specific_gifts !== null &&
        state.specific_gifts !== undefined;
    }
  
    if (field.key === "has_additional_wishes") {
      return (
        (state.has_additional_wishes !== null &&
          state.has_additional_wishes !== undefined) ||
        Boolean(state.additional_wishes)
      );
    }
  
    return (
      state[field.key] !== null &&
      state[field.key] !== undefined &&
      state[field.key] !== ""
    );
  }
  
  
  function formatBoolean(value) {
    if (value === null || value === undefined) {
      return "Not yet confirmed";
    }
  
    return value ? "Yes" : "No";
  }
  
  
  function formatList(items) {
    if (items === null || items === undefined) {
      return "Not yet provided";
    }
  
    if (items.length === 0) {
      return "None specified";
    }
  
    return items.join(", ");
  }
  
  
  function formatChildren(state) {
    if (state.has_children === false) {
      return "None";
    }
  
    if (!state.children || state.children.length === 0) {
      return "Not yet provided";
    }
  
    return state.children.join(", ");
  }
  
  
  function formatAdditionalWishes(state) {
    if (state.has_additional_wishes === false) {
      return "None specified";
    }
  
    if (state.additional_wishes) {
      return state.additional_wishes;
    }
  
    return "Not yet provided";
  }
  
  
  /* ========================================================= */
  /* Icons */
  /* ========================================================= */
  
  function Icon({ name }) {
    const common = {
      width: 14,
      height: 14,
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: "currentColor",
      strokeWidth: 1.8,
    };
  
  
    const paths = {
      user: (
        <>
          <circle cx="12" cy="8" r="3" />
          <path d="M5 20c.7-3.2 3.1-5 7-5s6.3 1.8 7 5" />
        </>
      ),
  
      globe: (
        <>
          <circle cx="12" cy="12" r="9" />
          <path d="M3 12h18" />
          <path d="M12 3c2.3 2.5 3.5 5.5 3.5 9s-1.2 6.5-3.5 9" />
          <path d="M12 3c-2.3 2.5-3.5 5.5-3.5 9s1.2 6.5 3.5 9" />
        </>
      ),
  
      users: (
        <>
          <circle cx="9" cy="8" r="3" />
          <path d="M3 20c.5-3.3 2.5-5 6-5s5.5 1.7 6 5" />
          <path d="M16 5.5a3 3 0 0 1 0 5.8" />
          <path d="M18 15c2 .6 3 2.1 3 5" />
        </>
      ),
  
      shield: (
        <>
          <path d="M12 3 20 6v5c0 5-3.2 8.5-8 10-4.8-1.5-8-5-8-10V6z" />
          <path d="m9 12 2 2 4-4" />
        </>
      ),
  
      gift: (
        <>
          <path d="M4 10h16v10H4z" />
          <path d="M3 7h18v3H3z" />
          <path d="M12 7v13" />
          <path d="M12 7H8.5A2.5 2.5 0 1 1 11 4.5z" />
          <path d="M12 7h3.5A2.5 2.5 0 1 0 13 4.5z" />
        </>
      ),
    };
  
  
    return (
      <span className="text-slate-400">
        <svg {...common}>
          {paths[name]}
        </svg>
      </span>
    );
  }