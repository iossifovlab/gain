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
  },
};
