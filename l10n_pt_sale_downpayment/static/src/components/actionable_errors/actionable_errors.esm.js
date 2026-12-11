import {ActionableErrors} from "@account/components/actionable_errors/actionable_errors";
import {patch} from "@web/core/utils/patch";

// Support a second action per alert row, rendered as a button by the
// inherited template. The first action stays the plain link.
patch(ActionableErrors.prototype, {
    async handleOnClick2(errorData) {
        if (errorData.action2?.view_mode) {
            errorData.action2.views = errorData.action2.view_mode
                .split(",")
                .map((mode) => [false, mode]);
            delete errorData.action2.view_mode;
        }
        if (errorData.action_call2) {
            const [model, method, args] = errorData.action_call2;
            await this.orm.call(model, method, [args]);
            this.env.model.action.doAction("soft_reload");
        } else {
            this.env.model.action.doAction(errorData.action2);
        }
    },
});
