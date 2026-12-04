/**
 * Vite plugin: inline the theme head script (task 27 contract) as the first
 * `<head>` child of index.html, so the theme is applied before first paint.
 * The script text comes from `themeHeadScript.ts`, shared with the tests.
 * No `vite` type import: this file is also type-checked by the app config.
 */
import { THEME_HEAD_SCRIPT } from './themeHeadScript.ts'

export interface HeadTag {
  tag: 'script'
  children: string
  injectTo: 'head-prepend'
}

export function themeHeadPlugin() {
  return {
    name: 'bob-theme-head-script',
    transformIndexHtml: {
      order: 'pre' as const,
      handler(_html: string): HeadTag[] {
        return [{ tag: 'script', children: THEME_HEAD_SCRIPT, injectTo: 'head-prepend' }]
      },
    },
  }
}
