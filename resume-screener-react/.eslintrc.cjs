module.exports = {
  root: true,
  env: { browser: true, es2021: true, node: true },
  extends: ["eslint:recommended", "plugin:react-hooks/recommended"],
  parserOptions: { ecmaVersion: "latest", sourceType: "module", ecmaFeatures: { jsx: true } },
  plugins: ["react-refresh"],
  ignorePatterns: ["dist", "node_modules", "public"],
  rules: { "no-unused-vars": ["warn", { argsIgnorePattern: "^_" }], "react-refresh/only-export-components": "off" },
};
