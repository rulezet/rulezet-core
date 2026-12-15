import TagFields from './TagFields.js';

const TagEditModal = {
    components: { TagFields },
    props: {
        csrf: { type: String, required: true },
        tagData: { type: Object, default: null }
    },
    emits: ['tag-updated', 'server-message'],
    delimiters: ['[[', ']]'],
    setup(props, { emit }) {
        const editTag = Vue.ref({ ...props.tagData });
        const isSubmitting = Vue.ref(false);
        const errorMessage = Vue.ref('');

        Vue.watch(() => props.tagData, (newVal) => {
            if (newVal) {
                editTag.value = { ...newVal };
                errorMessage.value = '';
            }
        });

        const updateTag = async () => {
            if (!editTag.value.name?.trim()) {
                errorMessage.value = "Tag name cannot be empty.";
                return;
            }

            errorMessage.value = '';
            isSubmitting.value = true;
            try {
                const response = await fetch(`/tags/edit_tag/${editTag.value.id}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrf },
                    body: JSON.stringify(editTag.value)
                });

                const result = await response.json();

                if (response.status === 200) {
                    const modalElement = document.getElementById('edit_tag_modal_');
                    const modal = bootstrap.Modal.getOrCreateInstance(modalElement);
                    modal.hide();
                    emit('tag-updated', { tag: result.tag || editTag.value, message: result.message, type: 'success-subtle' });
                } else {
                    errorMessage.value = result.message || "An error occurred.";
                }
            } catch (e) {
                errorMessage.value = "Connection error.";
            } finally {
                isSubmitting.value = false;
            }
        };

        return { editTag, updateTag, isSubmitting, errorMessage };
    },
    template: `
    <div class="modal fade tag-modal" id="edit_tag_modal_" tabindex="-1" aria-hidden="true">
        <div class="modal-dialog modal-dialog-centered modal-lg">
            <div class="modal-content">
                <div class="modal-header">
                    <div>
                        <h5 class="modal-title mb-0">Edit tag</h5>
                        <p class="modal-sub">[[ tagData && tagData.name ]]</p>
                    </div>
                    <button type="button" class="btn-close shadow-none" data-bs-dismiss="modal" aria-label="Close"></button>
                </div>
                <div class="modal-body">
                    <div v-if="errorMessage" class="tm-error"><i class="fa-solid fa-triangle-exclamation"></i>[[ errorMessage ]]</div>
                    <tag-fields v-model:tag="editTag"></tag-fields>
                </div>
                <div class="modal-footer">
                    <button type="button" class="tm-btn" data-bs-dismiss="modal">Cancel</button>
                    <button type="button" class="tm-btn tm-btn--primary" @click="updateTag" :disabled="isSubmitting || !(editTag.name || '').trim()">
                        <span v-if="isSubmitting" class="spinner-border spinner-border-sm"></span>
                        <i v-else class="fa-solid fa-check"></i>Save changes
                    </button>
                </div>
            </div>
        </div>
    </div>
    `
};
export default TagEditModal;