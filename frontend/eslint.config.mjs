import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = [
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      // Non-negotiable: prevent React client-side crashes from conditional/misordered hooks
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      // Standard Next.js client-side hydration/data-fetch effects trigger this React Compiler heuristic
      "react-hooks/set-state-in-effect": "warn",
      // Pragmatic allowances for existing dashboard code
      "@typescript-eslint/no-explicit-any": "off",
      "@next/next/no-img-element": "off",
    },
  },
];

export default eslintConfig;
