output "vpc_id" {
  value = aws_vpc.this.id
}

output "private_subnet_ids" {
  value = aws_subnet.private[*].id
}

output "cluster_name" {
  value = aws_eks_cluster.this.name
}

output "ecr_registry" {
  description = "Pass this to install.sh --registry"
  value       = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.region}.amazonaws.com"
}

output "bundle_bucket" {
  value = aws_s3_bucket.bundles.bucket
}

output "admin_instance_id" {
  value = var.enable_admin_host ? aws_instance.admin[0].id : null
}

output "next_steps" {
  description = "The runbook, filled in with your values."
  value       = <<-EOT
    1. Upload the bundle + tool binaries (from an authorised network):
         aws s3 cp ai-stack-bundle-1.0.0-linux-amd64.tar.gz s3://${aws_s3_bucket.bundles.bucket}/
         aws s3 cp kubectl s3://${aws_s3_bucket.bundles.bucket}/bin/ && aws s3 cp helm s3://${aws_s3_bucket.bundles.bucket}/bin/
    2. Open a shell on the admin host (no SSH, no public IP):
         aws ssm start-session --target ${var.enable_admin_host ? aws_instance.admin[0].id : "<instance-id>"} --region ${var.region}
    3. On the admin host:
         aws s3 cp --recursive s3://${aws_s3_bucket.bundles.bucket}/bin/ /usr/local/bin/ && sudo chmod +x /usr/local/bin/*
         aws s3 cp s3://${aws_s3_bucket.bundles.bucket}/ai-stack-bundle-1.0.0-linux-amd64.tar.gz . && tar -xzf ai-stack-bundle-*.tar.gz
         aws eks update-kubeconfig --name ${aws_eks_cluster.this.name} --region ${var.region}
         aws ecr get-login-password --region ${var.region} | docker login --username AWS --password-stdin ${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.region}.amazonaws.com
         kubectl apply -f storageclass-gp3.yaml -f kube-system-dns.yaml
         ./ai-stack-bundle-1.0.0-linux-amd64/scripts/install.sh --registry ${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.region}.amazonaws.com --values values-eks.yaml
  EOT
}
