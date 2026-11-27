# A private "jump host" for running install.sh INSIDE the VPC.
# No SSH keys, no port 22, no public IP: you reach it with AWS Systems Manager
# Session Manager (through the ssm/ssmmessages/ec2messages endpoints), and every
# session is logged.

data "aws_ssm_parameter" "al2023" {
  count = var.enable_admin_host ? 1 : 0
  name  = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_iam_role" "admin" {
  count              = var.enable_admin_host ? 1 : 0
  name               = "${var.name}-admin-host"
  assume_role_policy = data.aws_iam_policy_document.node_assume.json
}

resource "aws_iam_role_policy_attachment" "admin_ssm" {
  count      = var.enable_admin_host ? 1 : 0
  role       = aws_iam_role.admin[0].name
  policy_arn = "arn:${local.p}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "admin" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPushToOurReposOnly"
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer",
    ]
    resources = [for r in aws_ecr_repository.this : r.arn]
  }
  statement {
    sid       = "ReadBundles"
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.bundles.arn, "${aws_s3_bucket.bundles.arn}/*"]
  }
  statement {
    sid       = "UseTheKey"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [aws_kms_key.this.arn]
  }
  statement {
    sid       = "FindTheCluster"
    actions   = ["eks:DescribeCluster"]
    resources = [aws_eks_cluster.this.arn]
  }
}

resource "aws_iam_role_policy" "admin" {
  count  = var.enable_admin_host ? 1 : 0
  role   = aws_iam_role.admin[0].id
  policy = data.aws_iam_policy_document.admin.json
}

resource "aws_iam_instance_profile" "admin" {
  count = var.enable_admin_host ? 1 : 0
  name  = "${var.name}-admin-host"
  role  = aws_iam_role.admin[0].name
}

resource "aws_security_group" "admin" {
  count       = var.enable_admin_host ? 1 : 0
  name        = "${var.name}-admin-host"
  description = "Admin host: no inbound at all; HTTPS out to the VPC only"
  vpc_id      = aws_vpc.this.id

  egress {
    description = "HTTPS to endpoints and the EKS API inside the VPC"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    description     = "S3 gateway endpoint (bundles, ECR layers, dnf repos)"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    prefix_list_ids = [aws_vpc_endpoint.s3.prefix_list_id]
  }
}

# Let the admin host talk to the private Kubernetes API.
resource "aws_vpc_security_group_ingress_rule" "api_from_admin" {
  count                        = var.enable_admin_host ? 1 : 0
  security_group_id            = aws_eks_cluster.this.vpc_config[0].cluster_security_group_id
  referenced_security_group_id = aws_security_group.admin[0].id
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  description                  = "kubectl/helm from the admin host"
}

resource "aws_instance" "admin" {
  count                       = var.enable_admin_host ? 1 : 0
  ami                         = data.aws_ssm_parameter.al2023[0].value
  instance_type               = "t3.large"
  subnet_id                   = aws_subnet.private[0].id
  associate_public_ip_address = false
  iam_instance_profile        = aws_iam_instance_profile.admin[0].name
  vpc_security_group_ids      = [aws_security_group.admin[0].id]

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_size = 100 # room to unpack a bundle and load its images
    volume_type = "gp3"
    encrypted   = true
    kms_key_id  = aws_kms_key.this.arn
  }

  # Docker comes from the Amazon Linux repos, which live in S3 (allowed by the
  # S3 endpoint policy). kubectl + helm binaries ride in the bundle bucket.
  user_data = <<-EOT
    #!/bin/bash
    dnf install -y docker tar gzip
    systemctl enable --now docker
    usermod -aG docker ssm-user || true
  EOT

  tags = { Name = "${var.name}-admin-host" }
}
