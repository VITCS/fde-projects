# The private registry (ECR) and the drop-zone for bundles (S3).

locals {
  # Must match the image names in charts/ai-stack/values.yaml
  repositories = ["postgres", "qdrant", "llama-cpp", "rag-api", "model-chat", "model-embed"]
}

resource "aws_ecr_repository" "this" {
  for_each = toset(local.repositories)

  name = "ai-stack/${each.key}"
  # IMMUTABLE: a tag can never be re-pointed at different bytes. (Locally we hit
  # exactly this: a rebuilt image with the same tag was silently ignored by nodes.)
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true # CVE scanning runs inside AWS: no internet needed
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.this.arn
  }
}

# Where operators drop the bundle (and kubectl/helm binaries) for the admin host.
resource "aws_s3_bucket" "bundles" {
  bucket_prefix = "${var.name}-bundles-"
}

resource "aws_s3_bucket_versioning" "bundles" {
  bucket = aws_s3_bucket.bundles.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "bundles" {
  bucket = aws_s3_bucket.bundles.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.this.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "bundles" {
  bucket                  = aws_s3_bucket.bundles.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

data "aws_iam_policy_document" "bundles" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.bundles.arn, "${aws_s3_bucket.bundles.arn}/*"]
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "bundles" {
  bucket = aws_s3_bucket.bundles.id
  policy = data.aws_iam_policy_document.bundles.json
}
