from datetime import date

from flask import Blueprint, redirect, render_template, request, url_for, current_app

payments_bp = Blueprint("payments", __name__, url_prefix="/payments")

PAYMENT_METHODS = ["Cash", "Check", "Credit Card", "ACH"]  # Matches the enum on tblpayments


def order_totals_sql():
    # An order's total is its line items, plus sales tax on those items, plus delivery.
    # Nothing is stored: it is worked out from tblorderdetails every time it is needed.
    return """
        SELECT o.OrderID, o.OrderDate, o.CustomerID,
               c.FirstName, c.LastName,
               COALESCE(d.Subtotal, 0) * (1 + o.TaxRate) + o.DeliveryCharge AS Total
        FROM tblorders o
        JOIN tblcustomers c ON c.CustomerID = o.CustomerID
        LEFT JOIN (
            SELECT OrderID, SUM(Quantity * UnitPrice) AS Subtotal
            FROM tblorderdetails
            GROUP BY OrderID
        ) d ON d.OrderID = o.OrderID
    """


def job_totals_sql():
    # A job's estimate is the sum of its service lines (hours times rate).
    # Lines with no hours or rate, such as subcontracted painting, count as 0.
    return """
        SELECT j.JobID, j.BidDate, j.CustomerID, j.JobDescription,
               c.FirstName, c.LastName,
               COALESCE(d.Estimate, 0) AS Estimate
        FROM tbljobs j
        JOIN tblcustomers c ON c.CustomerID = j.CustomerID
        LEFT JOIN (
            SELECT JobID, SUM(COALESCE(EstimatedHours * RateCharged, 0)) AS Estimate
            FROM tbljobdetails
            GROUP BY JobID
        ) d ON d.JobID = j.JobID
    """


def amount_paid(cur, column, record_id):
    # Adds up every payment applied to one order or one job.
    # The column name is chosen here, never taken from the page, so it is safe to drop in.
    column = "OrderID" if column == "OrderID" else "JobID"
    cur.execute(
        f"SELECT COALESCE(SUM(Amount), 0) AS Paid FROM tblpayments WHERE {column} = %s",
        (record_id,),
    )
    return cur.fetchone()["Paid"]


@payments_bp.route("/")
def index():
    # Optional customer filter puts the ID in the URL, e.g. /payments/?customer_id=4
    customer_id = request.args.get("customer_id", type=int)

    conn = current_app.get_connection()
    try:
        with conn.cursor() as cur:
            sql = """
                SELECT p.PaymentID, p.PaymentDate, p.Amount, p.PaymentMethod,
                       p.OrderID, p.JobID,
                       c.CustomerID, c.FirstName, c.LastName
                FROM tblpayments p
                JOIN tblcustomers c ON c.CustomerID = p.CustomerID
            """
            if customer_id:
                cur.execute(
                    sql + " WHERE p.CustomerID = %s ORDER BY p.PaymentDate DESC, p.PaymentID DESC",
                    (customer_id,),
                )
            else:
                cur.execute(sql + " ORDER BY p.PaymentDate DESC, p.PaymentID DESC")
            rows = cur.fetchall()

            customer = None
            if customer_id:
                cur.execute(
                    "SELECT CustomerID, FirstName, LastName FROM tblcustomers WHERE CustomerID = %s",
                    (customer_id,),
                )
                customer = cur.fetchone()
    finally:
        conn.close()

    total = sum(r["Amount"] for r in rows)
    return render_template("payments.html", payments=rows, customer=customer, total=total)


@payments_bp.route("/add", methods=["GET", "POST"])
def add_payment():
    # GET shows the form. POST saves the payment.
    # Arriving from an order or job page prefills what the payment is applied to,
    # e.g. /payments/add?order_id=10
    error = None

    conn = current_app.get_connection()
    try:
        if request.method == "POST":
            customer_id = request.form.get("customer_id", type=int)
            applies_to = request.form.get("applies_to", "").strip()
            payment_date = request.form.get("payment_date", "").strip()  # arrives as YYYY-MM-DD
            amount = request.form.get("amount", "").strip()
            method = request.form.get("payment_method", "").strip()

            # "order:10" or "job:4" or blank. Only one of the two is ever stored,
            # so an order balance and a job balance can never count the same payment twice.
            order_id = None
            job_id = None
            if applies_to.startswith("order:"):
                order_id = int(applies_to.split(":", 1)[1])
            elif applies_to.startswith("job:"):
                job_id = int(applies_to.split(":", 1)[1])

            if not all([customer_id, payment_date, amount, method]):
                error = "Fill in every field. Only what the payment is applied to is optional."
            elif method not in PAYMENT_METHODS:
                error = "Choose a payment method from the list."
            else:
                try:
                    if float(amount) <= 0:
                        error = "Amount must be more than zero."
                except ValueError:
                    error = "Amount must be a number."

            if not error and order_id:
                # An order can only take a payment from the customer whose order it is
                with conn.cursor() as cur:
                    cur.execute("SELECT CustomerID FROM tblorders WHERE OrderID = %s", (order_id,))
                    row = cur.fetchone()
                if not row:
                    error = "That order no longer exists."
                elif row["CustomerID"] != customer_id:
                    error = "That order belongs to a different customer."

            if not error and job_id:
                # Same check for jobs
                with conn.cursor() as cur:
                    cur.execute("SELECT CustomerID FROM tbljobs WHERE JobID = %s", (job_id,))
                    row = cur.fetchone()
                if not row:
                    error = "That job no longer exists."
                elif row["CustomerID"] != customer_id:
                    error = "That job belongs to a different customer."

            if not error:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO tblpayments
                            (CustomerID, OrderID, JobID, PaymentDate, Amount, PaymentMethod)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (customer_id, order_id, job_id, payment_date, amount, method),
                    )
                conn.commit()  # Nothing is saved until this runs

                # Back to whatever the payment was applied to, or the payments list
                if order_id:
                    return redirect(url_for("order_detail", order_id=order_id))
                if job_id:
                    return redirect(url_for("job_detail", job_id=job_id))
                return redirect(url_for("payments.index", customer_id=customer_id))

            form = request.form  # keep what was typed so nothing is lost on an error
        else:
            # A link from an order or job page says what this payment is for,
            # so the customer and the "applies to" box start already filled in
            order_id = request.args.get("order_id", type=int)
            job_id = request.args.get("job_id", type=int)
            customer_id = request.args.get("customer_id", type=int)
            applies_to = ""

            if order_id:
                applies_to = f"order:{order_id}"
                with conn.cursor() as cur:
                    cur.execute("SELECT CustomerID FROM tblorders WHERE OrderID = %s", (order_id,))
                    row = cur.fetchone()
                if row:
                    customer_id = row["CustomerID"]
            elif job_id:
                applies_to = f"job:{job_id}"
                with conn.cursor() as cur:
                    cur.execute("SELECT CustomerID FROM tbljobs WHERE JobID = %s", (job_id,))
                    row = cur.fetchone()
                if row:
                    customer_id = row["CustomerID"]

            form = {
                "customer_id": str(customer_id) if customer_id else "",
                "applies_to": applies_to,
                "payment_date": date.today().isoformat(),
                "amount": "",
                "payment_method": "",
            }

        with conn.cursor() as cur:
            cur.execute(
                "SELECT CustomerID, FirstName, LastName FROM tblcustomers ORDER BY LastName, FirstName"
            )
            customers = cur.fetchall()

            cur.execute(order_totals_sql() + " ORDER BY o.OrderID")
            orders = cur.fetchall()

            cur.execute(job_totals_sql() + " ORDER BY j.JobID")
            jobs = cur.fetchall()
    finally:
        conn.close()

    return render_template(
        "add_payment.html",
        customers=customers, orders=orders, jobs=jobs,
        methods=PAYMENT_METHODS, error=error, form=form,
    )
