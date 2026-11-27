# VPC endpoints: private doors to the handful of AWS services the cluster needs.
# Traffic to them never leaves the AWS network and never touches the internet.

locals {
  interface_endpoints = [
    "ecr.api",     # registry API (auth, manifests)
    "ecr.dkr",     # registry Docker endpoint (image pulls/pushes)
    "sts",         # IAM role credentials for nodes and pods
    "ec2",         # node bootstrap, EBS volumes, VPC CNI
    "eks",         # node registration with the control plane
    "eks-auth",    # EKS Pod Identity
    "logs",        # CloudWatch Logs (control-plane + app logs)
    "kms",         # decrypting secrets / volumes
    "ssm",         # Session Manager: admin access without SSH or bastions…
    "ssmmessages", # …
    "ec2messages", # …
  ]
}

resource "aws_security_group" "endpoints" {
  name        = "${var.name}-vpc-endpoints"
  description = "HTTPS from inside the VPC to AWS service endpoints"
  vpc_id      = aws_vpc.this.id

  ingress {
    description = "HTTPS from the VPC"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
  # No egress block: Terraform removes AWS's default "allow all outbound" rule.
}

resource "aws_vpc_endpoint" "interface" {
  for_each = toset(local.interface_endpoints)

  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = aws_subnet.private[*].id
  security_group_ids  = [aws_security_group.endpoints.id]
  private_dns_enabled = true

  tags = { Name = "${var.name}-${each.key}" }
}

# S3 is a "gateway" endpoint (a route, not a network card). ECR stores image
# layers in S3, so pulls need it. The policy narrows it to exactly the buckets
# we need, so it can't be used to copy data out to an attacker's bucket.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  policy            = data.aws_iam_policy_document.s3_endpoint.json

  tags = { Name = "${var.name}-s3" }
}

data "aws_iam_policy_document" "s3_endpoint" {
  statement {
    sid = "EcrImageLayers"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:GetObject"]
    resources = ["arn:${data.aws_partition.current.partition}:s3:::prod-${var.region}-starport-layer-bucket/*"]
  }

  statement {
    sid = "AmazonLinuxPackageRepos" # lets the admin host `dnf install docker` with no internet
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:GetObject"]
    resources = ["arn:${data.aws_partition.current.partition}:s3:::al2023-repos-${var.region}-*/*"]
  }

  statement {
    sid = "AirGapBundles"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.bundles.arn, "${aws_s3_bucket.bundles.arn}/*"]
  }
}
