# Copyright (C) 2026 Daniel Reis <dreis.pt@gmail.com>
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from . import models


def post_init_hook(env):
    env["l10n_pt.fiscal.provider"]._register_provider("faturacerto")
