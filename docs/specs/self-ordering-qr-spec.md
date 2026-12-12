Specification: QR Code Self-Ordering System
1. Objective

Implement a self-ordering system where customers scan a table-specific QR code to view the menu and submit orders. Orders must arrive at the cashier’s POS for review before being sent to the kitchen.

2. Goals
Unique, dynamic QR code generation for every table.
Mobile-responsive menu interface for customers.
Integration with existing Django restaurant and sales applications.
Global toggle to switch between “Menu Only” and “Self-Ordering” modes.
3. Scope of Work
Phase 1: Database Schema Updates
restaurant.Table Model:
Add qr_code_uuid (UUIDField) to uniquely identify tables via URL.
System Settings:
Add enable_self_ordering (BooleanField) to toggle the feature.
Phase 2: User Flow & Interface
Customer Scans QR: Points to a URL like /restaurant/menu/<uuid>/.
Menu View: Displays products and categories.
Submission:
If enable_self_ordering is True: Customer can “Send Order”.
If enable_self_ordering is False: Digital menu only (Order button hidden).
Cashier Review: Submitted orders appear in the POS dashboard as “Pending Review”.
Phase 3: Integration & Logic
Order Creation: Create a SalesInvoice or Order with is_posted=False.
Kitchen Flow: Once the cashier approves, the existing kitchen ticket workflow is triggered.
4. Technical Details
Model Changes

File: restaurant/models.py

python
import uuid
# ...
class Table(BranchScopedModel):
    # existing fields...
    qr_code_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

File: core/models.py (or relevant settings model)

python
class SystemSetting(models.Model):
    # ...
    enable_self_ordering = models.BooleanField(default=False)
URL Patterns
/restaurant/menu/<uuid:table_uuid>/ -> Customer menu view.
/restaurant/api/submit-order/ -> API endpoint for order submission.
5. Success Criteria
Each table has a unique, non-guessable URL.
Orders submitted via QR correctly link to the specific Table and Branch.
Cashier can see and edit the QR-submitted order before posting.
Feature toggle correctly restricts or enables ordering functionality.
Instructions for Copilot Agent:
Review the current restaurant/models.py and sales/models.py.
Implement the model changes and create migrations.
Prepare a simple view to verify that a table can be retrieved via its qr_code_uuid.
Do not proceed to UI development until models are verified.