// The v2 page of one import (v2/rule/url_github/import_loading.html): the components it adds to the shared logic
// (rule/url_github/_import_loading_script.html reads window.__rzImportComponents). Loaded before it, in order.
import ImportSkipped from '/static/js/rule/github/ImportSkipped.js';
import FormatChip from '/static/js/rule/formatChip.js';

window.__rzImportComponents = { 'import-skipped': ImportSkipped, 'format-chip': FormatChip };
