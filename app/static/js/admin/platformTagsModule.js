/**
 * platformTagsModule.js — "Platform tags" module of the one-page Bulk Field Parser.
 *
 * Pick or build a platform-tag config (platformTagConfigEditor.js), then launch the
 * `bulk_tag_platforms` job on the rules picked at the top of the page (scope).
 * Already-tagged rules are skipped: safe to re-run.
 */
import BulkImportRunner from '/static/js/tags/manage/BulkImportRunner.js'
import PlatformTagConfigEditor from '/static/js/admin/platformTagConfigEditor.js'

const { ref, computed } = Vue;

export default {
    name: 'PlatformTagsModule',
    delimiters: ['[[', ']]'],
    components: { BulkImportRunner, PlatformTagConfigEditor },
    props: {
        csrfToken:     { type: String, required: true },
        scope:         { type: Object, default: () => ({ rule_ids: 'ALL', format: '', summary: 'All rules' }) },
        resumeJobUuid: { type: String, default: null },
    },
    emits: ['notify', 'job-uuid-changed'],
    setup(props, { emit }) {
        const configId = ref(null)
        const configName = ref(null)
        function onConfigSelected({ id, name }) { configId.value = id; configName.value = name }
        const jobRunning = ref(false)

        const payload = computed(() => ({
            config_id:     configId.value,
            rule_ids:      props.scope.rule_ids,
            format_filter: props.scope.rule_ids === 'ALL' ? (props.scope.format || null) : null,
        }))
        const description = computed(() => configId.value
            ? `Config "${configName.value}" on ${props.scope.summary}. Already-tagged rules are skipped, safe to re-run.`
            : (props.resumeJobUuid ? 'Resumed job — see progress below.' : 'Pick or build a config above first.'))
        const notify = (m, c) => emit('notify', m, c)
        return { configId, onConfigSelected, jobRunning, payload, description, notify,
                 onJobUuidChanged: (u) => emit('job-uuid-changed', u) }
    },
    template: `
<div>
  <platform-tag-config-editor class="mb-4" :csrf-token="csrfToken"
      @notify="notify" @config-selected="onConfigSelected">
  </platform-tag-config-editor>

  <bulk-import-runner
      :csrf-token="csrfToken"
      endpoint="/account/admin/bulk_parse_fields/trigger_platform_tags"
      title="" :show-title="false"
      :description="description"
      icon="fa-solid fa-display" accent-color="#0d6efd"
      button-label="Launch" item-noun="rule"
      :payload="payload"
      :disabled="!configId"
      :show-idle-hint="false"
      :resume-job-uuid="resumeJobUuid"
      @job-uuid-changed="onJobUuidChanged"
      @job-running-changed="jobRunning = $event"
      @notify="notify">
  </bulk-import-runner>
</div>
`,
};
