/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: "var(--bg)",
        elev: "var(--bg-elev)",
        card: "var(--bg-card)",
        subtle: "var(--bg-subtle)",
        line: "var(--border)",
        "line-strong": "var(--border-strong)",
        ink: "var(--text)",
        muted: "var(--text-muted)",
        dim: "var(--text-dim)",
        accent: {
          DEFAULT: "var(--accent)",
          soft: "var(--accent-soft)",
          border: "var(--accent-border)",
        },
        ok: {
          DEFAULT: "var(--green)",
          soft: "var(--green-soft)",
          border: "var(--green-border)",
        },
        warn: {
          DEFAULT: "var(--amber)",
          soft: "var(--amber-soft)",
          border: "var(--amber-border)",
        },
        bad: {
          DEFAULT: "var(--red)",
          soft: "var(--red-soft)",
          border: "var(--red-border)",
        },
        violet: {
          DEFAULT: "var(--purple)",
          soft: "var(--purple-soft)",
          border: "var(--purple-border)",
        },
        cyan: {
          DEFAULT: "var(--cyan)",
          soft: "var(--cyan-soft)",
          border: "var(--cyan-border)",
        },
      },
      fontFamily: {
        sans: ["var(--sans)"],
        mono: ["var(--mono)"],
      },
      borderRadius: {
        card: "14px",
      },
      boxShadow: {
        card: "var(--shadow)",
      },
    },
  },
  plugins: [],
};
