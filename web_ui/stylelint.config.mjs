/** @type {import('stylelint').Config} */
export default {
  extends: 'stylelint-config-standard',
  defaultSeverity: 'warning',
  rules: {
    'alpha-value-notation': 'percentage',
    'color-function-notation': 'legacy',
    'selector-pseudo-element-no-unknown': [true, { ignorePseudoElements: ['ng-deep'] }],
    'selector-type-no-unknown': null,
    // Off: stylelint-config-standard 39 adds this rule, 29 did not. The CSS keeps
    // rgba() next to the legacy color-function-notation above.
    'color-function-alias-notation': null,
    // Off: stylelint-config-standard 39 adds this rule, 29 did not. The CSS keeps
    // the prefix notation (max-width) of the media queries.
    'media-feature-range-notation': null,
    // Off: the stylelint-config-recommended of 39 adds this rule. The CSS
    // keeps word-break: break-word.
    'declaration-property-value-keyword-no-deprecated': null,
    // Off: stylelint 14 did not check the hue of oklch(), stylelint 16 does.
    // The CSS keeps the unitless hues of its oklch() colors.
    'hue-degree-notation': null,
  },
  overrides: [
    {
      // Off for this file only: stylelint 14 did not check the alpha of
      // oklch(), stylelint 16 does. The file keeps its oklch() alpha 0.15.
      // The other files keep the percentage rule above.
      files: ['src/app/annotatables-table/annotatables-table.component.css'],
      rules: { 'alpha-value-notation': null },
    },
  ],
};
