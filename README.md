# AWS Lambda: PDF Invoice Generator

Standalone demo for a university project: a local client invokes an AWS Lambda function, the function validates fictitious invoice data, calculates totals, and returns a single-page PDF. The client saves the PDF to `output/`. Concurrent invocations and their durations can be tracked in CloudWatch.

The demo is built around the story of a fictitious company that invoices in bursts: eleven months of near silence, then hundreds of invoices at once at the end of the accounting period. This load profile highlights two properties of the serverless model, and each property has its own demo:

| Demo | Question | What to run |
|---|---|---|
| **A — cold and warm start** | What does it cost that the server does not exist between invoices? | `web_server.py` and the browser page |
| **B — burst behavior** | What happens when 200 invoices arrive at once? | `loadtest.py` against Lambda and against `baseline/` |

Both demos measure **the same code**. The function `src/invoice.py` runs both in Lambda and in the classic server in `baseline/`, so any difference in numbers comes from the execution model, not from application logic.

## How the demo is structured

| File | Role |
|---|---|
| `src/invoice.py` | Validation, VAT calculation, and PDF rendering. No dependencies. |
| `src/handler.py` | Lambda handler. Adds execution-environment telemetry (`meta`) to the invoice. |
| `main.py` | Local client: `invoke_invoice`, boto3 client creation, bulk generation. |
| `web_server.py`, `web/index.html` | Demo A: page that highlights individual execution environments with colors. |
| `baseline/server.py`, `baseline/Dockerfile` | Demo B: classic always-on server with the same logic. |
| `loadtest.py` | Demo B: burst, percentiles, latency histogram, and CSV. |
| `template.yaml` | Function, log group, IAM role, and CloudWatch dashboard. |

### Telemetry `meta`

Every function response contains a `meta` block, without which the demos would not be visible:

| Field | Meaning |
|---|---|
| `instance_id` | Random ID created during environment initialization. Same value = the same environment served both invocations. |
| `cold_start` | `true` only on the first invocation in a given environment. |
| `init_ms` | Time from module import to handler entry. The authoritative value is `Init Duration` in the CloudWatch log; `init_ms` is the portion our own code can measure. |
| `duration_ms` | Invoice processing time. |
| `invocations` | How many times this environment has already responded. |

The optional request field `simulate_io_ms` (0 to 5000) stands in for an ERP or payment-gateway call that a real invoicing service would make. The default is zero, so demo A measures only the cold start. Demo B sets it to 200 ms to show how requests queue.

The function has no web backend, database, or third-party dependencies. PDF is created with the Python standard library. Docker is not required for `sam build` or deploying this demo; do not use the `--use-container` flag. Docker is only needed for the comparison server in demo B, and even that can be run directly via `python baseline/server.py`. Boto3 is installed only for the local client. SAM may store the deployment package in S3 during deployment, but S3 is not part of the application runtime. [Build with SAM](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/serverless-sam-cli-using-build.html), [deploy with SAM](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/deploying-options.html)

## Prerequisites

- AWS account and configured credentials for region `eu-north-1`.
- AWS SAM CLI and Python 3.14 on the local machine.
- For deployment, permissions for CloudFormation, Lambda, IAM, CloudWatch, and SAM artifacts in S3. With `sam deploy --guided`, confirm creation of the IAM role from the template.
- To run the client alone, permission `lambda:InvokeFunction` scoped to function `invoice-pdf-generator` is enough. In the example replace `<ACCOUNT_ID>` with your AWS account number:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "lambda:InvokeFunction",
    "Resource": "arn:aws:lambda:eu-north-1:<ACCOUNT_ID>:function:invoice-pdf-generator"
  }]
}
```

[Lambda API permissions](https://docs.aws.amazon.com/lambda/latest/dg/lambda-api-permissions-ref.html) explain scoping the action to the function ARN. Use only fictitious customer data; this PDF output is not a legally valid invoice.

## Deployment

From the repository root, switch to the standalone demo directory:

```sh
cd aws_invoice
sam validate --lint
sam build
sam deploy --guided --region eu-north-1
```

On first deployment, enter stack name `invoice-pdf-demo`, region `eu-north-1`, allow creation of the IAM role, and save the SAM settings. When finished, the stack should contain function `invoice-pdf-generator`, log group `/aws/lambda/invoice-pdf-generator` with seven-day retention, and dashboard `invoice-pdf-demo-invoice-pdf`. [SAM deployment procedure](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/using-sam-cli-deploy.html)

## Running a single PDF

From the `aws_invoice/` directory, prepare the local environment and run the client:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r client-requirements.txt
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python main.py
```

The client sends a fictitious invoice with two consultations and one analysis. It prints the path to `output/invoice-<ID>.pdf`; open the PDF in a browser and verify the total **EUR 133.71**. A different function name can be set via `INVOICE_LAMBDA_NAME`; the default is `invoice-pdf-generator`.

## Demo A: cold and warm start

To run the web demo, use the same virtual environment and AWS credentials as for the local client:

```sh
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python web_server.py
```

Open `http://127.0.0.1:8000`, enter a fictitious customer name and service counts, and click **Generate PDF with Lambda**.

Below the form a row is added for each invocation. **The colored bar on the left marks the execution environment** that created the invoice:

- red badge **Cold** means the environment had to be created; the row shows `init_ms`,
- green badge **Warm** means AWS reused an existing environment and shows how many times it has already responded,
- **same color = same container.** When a new color appears after a pause, AWS has discarded the previous environment.

The **Burst** button sends the selected number of invocations at once; next to it you can switch size to **10, 25 or 50**. Several different colors appear in the list at the same time because one environment serves only one request at a time. The **Environments** counter in the header is direct evidence of horizontal scaling.

Above the invocation list is a **concurrent executions over time chart**. After pressing Burst, the curve jumps from zero — that many invocations ran at that moment concurrently, with no manual configuration. The large number in the chart header is the peak, i.e. the highest measured concurrency. When the burst fades, the curve returns to zero: this is *scale to zero*, a state where nothing runs and nothing is billed. Orange marks below the axis denote cold starts, so you can see how many environments had to be created from scratch for that peak. The strongest contrast comes from size 50 run right after a forced cold start; a second run of the same size will have significantly fewer marks.

The X axis of the chart measures **browser-observed response time**, not Lambda `Duration`. The curve is therefore slightly wider than the `ConcurrentExecutions` metric in CloudWatch because it includes the local server and network. The shape of the peak is the same and that is the point; take the absolute width from CloudWatch.

### Forcing a cold start before a presentation

AWS does not guarantee when a warm environment will be discarded, so a cold start cannot be triggered by waiting. The reliable way is to change the function configuration — this discards all existing environments and the next invocation is guaranteed to be cold:

```sh
aws lambda update-function-configuration \
  --function-name invoice-pdf-generator \
  --region eu-north-1 \
  --environment "Variables={COLD_START_EPOCH=$(date +%s)}"
```

Before the next invocation, wait for the configuration to take effect:

```sh
aws lambda wait function-updated-v2 \
  --function-name invoice-pdf-generator --region eu-north-1
```

The same variable can also be set via the `ColdStartEpoch` parameter in the template if you prefer `sam deploy`.

The local Python server serves the page and uses boto3 to invoke the Lambda function. AWS credentials stay on your machine and are not sent to the browser. The PDF travels in the JSON response as Base64 so the page can display telemetry next to the download link. This demo does not add API Gateway, Function URL, S3, or other AWS resources. Stop the server with **Ctrl+C**.

### Smoke check — verification after deployment

Verify invalid input with a direct synchronous invocation of the same function from `aws_invoice/`. An unknown SKU should return `ok: false` and `error.code: invalid_invoice`:

```sh
.venv/bin/python - <<'PY'
import json
from datetime import date
import boto3

payload = {
    "invoice_id": "INVALID-DEMO",
    "issue_date": date.today().isoformat(),
    "customer_name": "University Demo Customer",
    "items": [{"sku": "unknown", "quantity": 1}],
}
client = boto3.client("lambda", region_name="eu-north-1")
response = client.invoke(
    FunctionName="invoice-pdf-generator",
    InvocationType="RequestResponse",
    Payload=json.dumps(payload).encode("utf-8"),
)
result = json.load(response["Payload"])
print(result)
assert result == {"ok": False, "error": {"code": "invalid_invoice"}}
PY
```

This expected validation response does not increase the Lambda `Errors` metric because the handler handled the error. The `Invocations` metric counts this invocation as well.

## Demo B: burst behavior

The demo compares two deployment modes for **the same invoicing logic**. First the classic always-on server, then Lambda. Both receive the same number of requests, the same concurrency, and the same simulated ERP call time.

### 1. Classic server

The image is built from the `aws_invoice/` directory so that `src/invoice.py` is in context:

```sh
docker build -f baseline/Dockerfile -t classic-invoice-server .
docker run --rm -p 8080:8080 classic-invoice-server
```

In a second terminal, run the burst:

```sh
.venv/bin/python loadtest.py --target http \
  --requests 200 --concurrency 100 --simulate-io-ms 200
```

Expected result: throughput stalls at about five requests per second (one 200 ms call after another), the latency histogram is a steadily rising queue, and `unique instances` is **1**. With the default ten-second timeout, some requests end as `timeout` — exactly when a customer would see an error.

The server is not intentionally slowed down. It is a single process handling one request at a time, exactly how a small service is typically deployed first. More workers would shift the ceiling but not remove it; the chosen machine size still applies.

### 2. Same work on Lambda

```sh
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python loadtest.py --target lambda \
  --requests 200 --concurrency 100 --simulate-io-ms 200
```

Expected result: no timeouts, p99 under a second, and `unique instances` in the dozens — each environment served one or two requests. Both runs write CSV to `results/`, so numbers can be pasted into a presentation.

The tool uses a boto3 client with a pool sized according to `--concurrency` and with **retries disabled**. The default pool has ten connections, so without this adjustment the burst would queue in the client and the measurement would reflect boto3, not Lambda. Disabled retries ensure throttled calls remain visible in statistics instead of being silently retried to success.

### 3. The other side: elasticity has a ceiling

Serverless is not unlimited. Temporarily limit the function concurrency and repeat the burst:

```sh
aws lambda put-function-concurrency \
  --function-name invoice-pdf-generator --region eu-north-1 \
  --reserved-concurrent-executions 10

AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python loadtest.py --target lambda \
  --requests 200 --concurrency 100 --simulate-io-ms 200 --label lambda-throttled
```

The summary gains a non-zero `throttled` row and the `Throttles` metric spikes in CloudWatch. Then remove the limit:

```sh
aws lambda delete-function-concurrency \
  --function-name invoice-pdf-generator --region eu-north-1
```

Related is a limitation this demo intentionally does not have: a real invoicing service would write to a database and a hundred concurrent functions means a hundred connection attempts. This is why RDS Proxy or DynamoDB is used in practice.

### Simple bulk invocation

If you just want to generate multiple PDF files without measuring, the original client will do:

```sh
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python main.py --count 10 --parallel 5
```

Each invocation gets a unique ID and its own file in `output/`. `--parallel 5` is the client limit; measured `ConcurrentExecutions` may be lower when short invocations finish before the next ones.

## CloudWatch

In the AWS console open **CloudWatch → Logs → Log groups → `/aws/lambda/invoice-pdf-generator`**. Check **Retention: 7 days** and events with `request_id`, `invoice_id`, `item_count`, `outcome`, `instance_id`, and `cold_start`. For invalid input, `outcome=invalid_invoice` should appear.

On a cold start the runtime also prints a `REPORT` line with **`Init Duration`**. This is the authoritative cost of creating the environment; `init_ms` from our telemetry is only the part application code can measure. Find cold starts of the last burst with this query in **Logs Insights**:

```
fields @timestamp, @initDuration, @duration
| filter ispresent(@initDuration)
| sort @timestamp desc
| limit 20
```

Then open **CloudWatch → Dashboards → `invoice-pdf-demo-invoice-pdf`**. Widgets read the function metrics in the region where the stack is deployed (the dashboard itself is global). Watch these values before and after running the demo:

| Metric | What it shows |
|---|---|
| `Invocations` | Number of invocations including validation error. |
| `Duration` | Average and maximum. Maximum reveals cold starts; average hides them in a burst. |
| `ConcurrentExecutions` | Highest number of concurrently running executions in the interval. For demo B this is a curve from zero to dozens and back to zero. |
| `Errors` | Unhandled function errors; normally zero during the demo. |
| `Throttles` | Rejected invocations due to concurrency limits. Zero unless you intentionally limit concurrency per step 3 of demo B. |

Lambda sends metrics to CloudWatch in **one-minute intervals**. After a burst, wait for the next data point and refresh the dashboard; zero may appear as a missing point in some graphs. [Lambda metrics in CloudWatch](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics.html), [Lambda logs](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-cloudwatchlogs.html)

## Costs

The demo runs within the AWS Free Tier for new accounts and otherwise costs cents per run. The function has 512 MB / 15 s; outside a burst concurrency is zero.

Exact rates vary by region — check official pricing before deploying:

- **Lambda** — billed for invocations and GB-seconds; 200 invocations in demo B is on the order of cents.
- **CloudWatch Logs** — billed for ingestion and storage; log group has 7-day retention and is removed on `sam delete`.
- **CloudWatch Dashboard** — billed monthly while the stack exists.
- **SAM S3 artifacts** — SAM bucket is not removed by `sam delete` without `--s3-bucket` — check manually.

Verify prices at [AWS Lambda pricing](https://aws.amazon.com/lambda/pricing/) and [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/) for region `eu-north-1`. Deploy only to your own account and run `sam delete` after the demo. The repository contains no real billing data — the PDF contains only a fictitious example with total EUR 133.71.

## Cleanup after presentation

From the `aws_invoice/` directory, remove only this demo's stack:

```sh
sam delete --stack-name invoice-pdf-demo --region eu-north-1
```

SAM will ask for confirmation to delete the stack and its deployment artifacts. This command does not delete the SAM S3 bucket unless you pass `--s3-bucket`. A managed or shared bucket may be used by other stacks; do not delete it without verification. A separate bucket dedicated to this demo should only be deleted after confirming nothing else uses it. [`sam delete` command](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/sam-cli-command-reference-sam-delete.html)

The existing Lambda `string-reversal` is not part of this stack. To check its status before and after cleanup you can use the AWS CLI:

```sh
aws lambda get-function-configuration \
  --function-name string-reversal \
  --region eu-north-1 \
  --query '{Arn:FunctionArn,CodeSha256:CodeSha256,LastModified:LastModified}'
```

The root `main.py` remains a standalone smoke test for the `string-reversal` function.
