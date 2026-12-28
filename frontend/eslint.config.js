import tsParser from '@typescript-eslint/parser'
import tsPlugin from '@typescript-eslint/eslint-plugin'
import reactHooks from 'eslint-plugin-react-hooks'

export default [{
  files: ['src/**/*.{ts,tsx}', 'vite.config.ts'],
  languageOptions: { parser: tsParser, parserOptions: { ecmaVersion: 2022, sourceType: 'module', ecmaFeatures: { jsx: true } } },
  plugins: { '@typescript-eslint': tsPlugin, 'react-hooks': reactHooks },
  rules: { ...tsPlugin.configs.recommended.rules, ...reactHooks.configs.recommended.rules },
}]
