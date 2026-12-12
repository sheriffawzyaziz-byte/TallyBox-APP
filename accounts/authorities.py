AUTHORITY_GROUPS = (
    {
        "key": "pos",
        "name_en": "POS Authorities",
        "name_ar": "POS Authorities",
        "permissions": (
            ("pos.access", "Access POS", "Access POS", "Open the POS screen.", "Open the POS screen."),
            ("pos.open_day", "Open business day", "Open business day", "Open the branch business day before opening tills.", "Open the branch business day before opening tills."),
            ("pos.open_till", "Open till", "Open till", "Open a new cashier till.", "Open a new cashier till."),
            ("pos.close_till", "Close own till", "Close own till", "Close the cashier's own till.", "Close the cashier's own till."),
            ("pos.print_till_report", "Print till report", "Print till report", "Print the cashier close receipt or till report.", "Print the cashier close receipt or till report."),
            ("pos.transfer_orders", "Transfer open orders", "Transfer open orders", "Transfer open orders to another cashier with an open till.", "Transfer open orders to another cashier with an open till."),
            ("pos.view_till_variance", "View till variances", "View till variances", "View expected cash and till variances.", "View expected cash and till variances."),
            ("pos.complete_sale", "Complete sales", "Complete sales", "Complete and post a POS sale.", "Complete and post a POS sale."),
            ("pos.edit_cart", "Edit cart", "Edit cart", "Change quantities or remove items before completing a sale.", "Change quantities or remove items before completing a sale."),
            ("pos.apply_discount", "Apply discounts", "Apply discounts", "Apply a discount during a POS sale.", "Apply a discount during a POS sale."),
            ("pos.void_items", "Void cart items", "Void cart items", "Void one or more items in the open POS cart.", "Void one or more items in the open POS cart."),
            ("restaurant.manage_tables", "Add and Edit Table", "Add and Edit Table", "Create table sections, add tables, and edit or delete tables.", "Create table sections, add tables, and edit or delete tables."),
            ("pos.process_returns", "Process returns", "Process returns", "Register a return against a posted sales invoice.", "Register a return against a posted sales invoice."),
            ("pos.approve_late_return", "Approve late returns", "Approve late returns", "Approve a return requested after the configured payment window.", "Approve a return requested after the configured payment window."),
            ("pos.approve_discount", "Approve discounts", "Approve discounts", "Approve restaurant order discounts requested by another cashier using manager PIN.", "Approve restaurant order discounts requested by another cashier using manager PIN."),
            ("pos.print_receipts", "Print receipts", "Print receipts", "Print a POS receipt.", "Print a POS receipt."),
            ("pos.reprint_guest_check", "Reprint Guest Check", "Reprint Guest Check", "Reprint a restaurant Guest Check.", "Reprint a restaurant Guest Check."),
            ("pos.reprint_invoice", "Reprint Invoice", "Reprint Invoice", "Reprint a paid restaurant Invoice.", "Reprint a paid restaurant Invoice."),
            ("pos.reprint_payment_receipt", "Reprint Payment Receipt", "Reprint Payment Receipt", "Reprint a restaurant payment receipt.", "Reprint a restaurant payment receipt."),
            ("pos.end_of_day", "End of Day", "End of Day", "Close all branch tills and finalize the business day.", "Close all branch tills and finalize the business day."),
            ("pos.cancel_sales", "Cancel unpaid sales", "Cancel unpaid sales", "Cancel a draft or unpaid sales invoice.", "Cancel a draft or unpaid sales invoice."),
        ),
    },
    {
        "key": "customers",
        "name_en": "Customer Authorities",
        "name_ar": "Customer Authorities",
        "permissions": (
            ("customers.view", "View customers", "View customers", "View customer records.", "View customer records."),
            ("customers.create", "Create customers", "Create customers", "Add a customer record.", "Add a customer record."),
            ("customers.edit", "Edit customers", "Edit customers", "Change customer details.", "Change customer details."),
            ("customers.manage_status", "Manage customer status", "Manage customer status", "Activate or deactivate customer records.", "Activate or deactivate customer records."),
        ),
    },
    {
        "key": "inventory",
        "name_en": "Inventory Authorities",
        "name_ar": "Inventory Authorities",
        "permissions": (
            ("inventory.view", "View inventory", "View inventory", "View products and stock quantities.", "View products and stock quantities."),
            ("inventory.manage_products", "Manage products", "Manage products", "Create products or change product details.", "Create products or change product details."),
            ("inventory.manage_suppliers", "Manage suppliers", "Manage suppliers", "View, create, and edit supplier records.", "View, create, and edit supplier records."),
            ("inventory.create_purchases", "Create purchases", "Create purchases", "Create purchase orders.", "Create purchase orders."),
            ("inventory.post_purchases", "Post purchases", "Post purchases", "Post purchase orders and update stock.", "Post purchase orders and update stock."),
            ("inventory.spot_check", "Perform inventory spot checks", "Perform inventory spot checks", "Record a physical stock count and reconcile balances.", "Record a physical stock count and reconcile balances."),
            ("inventory.count_stocktakes", "Count stocktakes", "Count stocktakes", "Create and count physical inventory stocktakes.", "Create and count physical inventory stocktakes."),
            ("inventory.approve_stocktake", "Approve stocktakes", "Approve stocktakes", "Approve counted stocktake sessions and post variances.", "Approve counted stocktake sessions and post variances."),
            ("inventory.create_transfers", "Create inventory transfers", "Create inventory transfers", "Create draft inter-branch inventory transfers.", "Create draft inter-branch inventory transfers."),
            ("inventory.dispatch_transfers", "Dispatch inventory transfers", "Dispatch inventory transfers", "Dispatch transfer lines from the source branch.", "Dispatch transfer lines from the source branch."),
            ("inventory.receive_transfers", "Receive inventory transfers", "Receive inventory transfers", "Receive dispatched transfer lines at the destination branch.", "Receive dispatched transfer lines at the destination branch."),
            ("inventory.view_costs", "View inventory costs", "View inventory costs", "View item costs and cost adjustment history.", "View item costs and cost adjustment history."),
        ),
    },
    {
        "key": "manage",
        "name_en": "Manage Authorities",
        "name_ar": "Manage Authorities",
        "permissions": (
            ("manage.view_settings", "View system settings", "View system settings", "Open and view system settings.", "Open and view system settings."),
            ("manage.edit_settings", "Edit system settings", "Edit system settings", "Change system and branch settings.", "Change system and branch settings."),
            ("manage.create_roles", "Create roles", "Create roles", "Create roles and assign authorities to them.", "Create roles and assign authorities to them."),
            ("manage.create_users", "Add user", "Add user", "Create user accounts and assign roles.", "Create user accounts and assign roles."),
            ("manage.manage_till", "Manage tills and treasury", "Manage tills and treasury", "Open and close tills, record cash operations, and view treasury.", "Open and close tills, record cash operations, and view treasury."),
        ),
    },
    {
        "key": "reports",
        "name_en": "Reports Authorities",
        "name_ar": "Reports Authorities",
        "permissions": (
            ("reports.view_payments", "View Payments report", "View Payments report", "Open the Payments report.", "Open the Payments report."),
            ("reports.view_sales", "View Sales report", "View Sales report", "Open the Sales report.", "Open the Sales report."),
            ("reports.view_inventory", "View Inventory report", "View Inventory report", "Open the Inventory report.", "Open the Inventory report."),
            ("reports.view_cost_adjustments", "View Cost Adjustment History", "View Cost Adjustment History", "Open the Cost Adjustment History report.", "Open the Cost Adjustment History report."),
            ("reports.view_tills", "View Tills Report", "View Tills Report", "Open the Tills Report.", "Open the Tills Report."),
            ("reports.view_voids_returns", "View Voids & Returns Report", "View Voids & Returns Report", "Open the Voids & Returns Report.", "Open the Voids & Returns Report."),
        ),
    },
    {
        "key": "dashboard",
        "name_en": "Dashboard Authorities",
        "name_ar": "Dashboard Authorities",
        "permissions": (
            ("dashboard.view", "View dashboard", "View dashboard", "Open the dashboard and view its business summary.", "Open the dashboard and view its business summary."),
        ),
    },
    {
        "key": "modified_discounts",
        "name_en": "Modified Discounts Authorities",
        "name_ar": "Modified Discounts Authorities",
        "permissions": (
            ("restaurant.manage_modified_discounts", "Open and manage Modified Discounts", "Open and manage Modified Discounts", "Open the Modified Discounts page and create, update, or deactivate discount definitions.", "Open the Modified Discounts page and create, update, or deactivate discount definitions."),
        ),
    },
    {
        "key": "restaurant",
        "name_en": "Restaurant Authorities",
        "name_ar": "Restaurant Authorities",
        "permissions": (
            ("restaurant.access", "Access restaurant", "Access restaurant", "Open restaurant order and service screens.", "Open restaurant order and service screens."),
            ("restaurant.manage_orders", "Manage orders", "Manage orders", "Create, update, cancel, and settle restaurant orders.", "Create, update, cancel, and settle restaurant orders."),
            ("restaurant.can_void_sent_items", "Void sent items without PIN", "Void sent items without PIN", "Void restaurant order items already sent to the kitchen without manager PIN approval.", "Void restaurant order items already sent to the kitchen without manager PIN approval."),
            ("restaurant.can_comp_items", "Comp items without PIN", "Comp items without PIN", "Comp restaurant order items without manager PIN approval.", "Comp restaurant order items without manager PIN approval."),
            ("restaurant.can_apply_discount", "Apply discounts without PIN", "Apply discounts without PIN", "Apply discounts to restaurant orders without manager PIN approval.", "Apply discounts to restaurant orders without manager PIN approval."),
            ("restaurant.can_process_returns", "Process returns without PIN", "Process returns without PIN", "Process restaurant order returns without manager PIN approval.", "Process restaurant order returns without manager PIN approval."),
            ("restaurant.manage_menu", "Manage menu", "Manage menu", "Manage menu categories, items, modifiers, and recipes.", "Manage menu categories, items, modifiers, and recipes."),
            ("restaurant.manage_digital_menu", "Manage Digital Menu Studio", "Manage Digital Menu Studio", "Open, configure, preview, and publish the customer-facing digital menu.", "Open, configure, preview, and publish the customer-facing digital menu."),
            ("restaurant.assign_item_printers", "Assign printers to menu items", "Assign printers to menu items", "Select or change the kitchen printers routed for each menu item.", "Select or change the kitchen printers routed for each menu item."),
        ),
    },
)

AUTHORITY_CHOICES = tuple(
    (code, label_en)
    for group in AUTHORITY_GROUPS
    for code, label_en, _, _, _ in group["permissions"]
)
