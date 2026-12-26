import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        terminal: {
          bg: "#090d14",
          panel: "#101722",
          border: "#1e293b",
          accent: "#38bdf8",
          profit: "#10b981",
          loss: "#ef4444",
          warn: "#f59e0b",
        },
      },
    },
  },
  plugins: [],
};

export default config;
