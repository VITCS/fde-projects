# The isolated network. What makes it "air-gapped" is mostly what is NOT here:
#   ✗ no aws_internet_gateway          (nothing can reach the internet directly)
#   ✗ no aws_nat_gateway               (nothing can reach it indirectly)
#   ✗ no aws_egress_only_internet_gateway / IPv6  (no sneaky v6 path either)
#   ✗ no public subnets, no public IPs
# `make tf-check` fails if any of those ever appear in this folder.

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, var.az_count)
}

resource "aws_vpc" "this" {
  cidr_block = var.vpc_cidr

  # Both are required so interface endpoints can answer for public AWS names
  # (e.g. api.ecr.us-east-1.amazonaws.com resolves to a PRIVATE IP in this VPC).
  enable_dns_support   = true
  enable_dns_hostnames = true

  # IPv4 only. Our local demo caught a node leaking to Docker Hub over IPv6.
  assign_generated_ipv6_cidr_block = false

  tags = { Name = var.name }
}

resource "aws_subnet" "private" {
  count = var.az_count

  vpc_id                  = aws_vpc.this.id
  cidr_block              = cidrsubnet(var.vpc_cidr, 4, count.index) # /20 each: ~4,000 IPs for pods
  availability_zone       = local.azs[count.index]
  map_public_ip_on_launch = false

  tags = {
    Name                              = "${var.name}-private-${local.azs[count.index]}"
    "kubernetes.io/role/internal-elb" = "1" # internal load balancers only
  }
}

# A route table with NO routes besides the implicit "VPC-local" one.
# The S3 gateway endpoint (endpoints.tf) adds a route to S3's prefix list only.
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name}-private" }
}

resource "aws_route_table_association" "private" {
  count          = var.az_count
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# Take control of the VPC's default security group and strip all its rules,
# so nothing can accidentally use its "allow all outbound" default (CIS AWS 5.4).
resource "aws_default_security_group" "default" {
  vpc_id = aws_vpc.this.id
}

# ---- VPC Flow Logs: evidence that nothing ever tried (or managed) to leave ----
resource "aws_cloudwatch_log_group" "flow" {
  name              = "/vpc/${var.name}/flow-logs"
  retention_in_days = 365
  kms_key_id        = aws_kms_key.this.arn
}

data "aws_iam_policy_document" "flow_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["vpc-flow-logs.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "flow" {
  name               = "${var.name}-flow-logs"
  assume_role_policy = data.aws_iam_policy_document.flow_assume.json
}

data "aws_iam_policy_document" "flow" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["${aws_cloudwatch_log_group.flow.arn}:*"]
  }
}

resource "aws_iam_role_policy" "flow" {
  role   = aws_iam_role.flow.id
  policy = data.aws_iam_policy_document.flow.json
}

resource "aws_flow_log" "this" {
  vpc_id          = aws_vpc.this.id
  traffic_type    = "ALL"
  log_destination = aws_cloudwatch_log_group.flow.arn
  iam_role_arn    = aws_iam_role.flow.arn
}
